"""Portable offline history using invented bytes, never the private archive."""

from contextlib import closing
import gzip
from hashlib import sha256
from io import BytesIO
import sqlite3
from zipfile import ZipFile

import pytest

from tools import testudo_history as history


DAY = "2025-01-02"
FOLLOWING = "2025-01-03"


@pytest.fixture
def destination(tmp_path):
    tmp_path.chmod(0o700)
    return tmp_path / "history.sqlite"


def seed(db):
    value = b"X" * (history._CHUNK + 5)
    for name in ("a", "b"):
        history._store(db, name, BytesIO(value), sha256(value).hexdigest(), len(value))
    db.execute("INSERT INTO sessions VALUES (?,?,?)", (DAY, "reconstructed", '{"positions":[]}'))


@pytest.fixture
def saved(destination):
    return destination, history._publish(destination, seed)


def test_verified_reader_and_distinct_later_sessions(saved):
    path, root = saved
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM chunks").fetchone() == (2,)
    with history.History(path, root) as reader:
        assert reader.read("a") == reader.read("b") == b"X" * (history._CHUNK + 5)
        assert reader.session(DAY)["provenance"] == "reconstructed"
        with pytest.raises(KeyError):
            reader.read("missing")
        with pytest.raises(KeyError):
            reader.session(FOLLOWING)
    replacement = history.append_day(path, root, FOLLOWING, {"held": 4}, {"data": b"inputs"}, "native")
    assert root != replacement
    history.verify(path, replacement)
    with history.History(path, replacement) as reader:
        assert reader.read(f"daily/{FOLLOWING}/data") == b"inputs"
        assert reader.session(DAY)["outcome"] == {"positions": []}
        assert reader.session(FOLLOWING)["outcome"] == {"held": 4}
    with pytest.raises(ValueError, match="pin mismatch"):
        history.append_day(path, root, "2025-01-06", {"x": 1}, {"input": b"d"}, "native")
    with pytest.raises(ValueError, match="newer"):
        history.append_day(path, replacement, FOLLOWING, {"x": 1}, {"item": b"x"}, "native")
    with pytest.raises(FileExistsError):
        history._publish(path, seed)
    history.verify(path, replacement)


@pytest.mark.parametrize("invalid", ["/etc/config", ".", "../sibling", "c:/outside", "a//b"])
def test_failed_append_rolls_back_all_items(saved, invalid):
    path, root = saved
    with pytest.raises(ValueError):
        history.append_day(path, root, FOLLOWING, {"x": 1}, {"one": b"1", invalid: b"2"}, "native")
    history.verify(path, root)


@pytest.mark.parametrize("bad,length", [(b"X", 0), (b"X", 3), (b"Y", 1)])
def test_refuse_partial_or_changed_stage(destination, bad, length):
    with pytest.raises(ValueError):
        history._publish(destination, lambda db: history._store(
            db, "a", BytesIO(bad), sha256(b"X").hexdigest(), length))
    assert not destination.exists()


@pytest.mark.parametrize("change", [
    "UPDATE chunks SET data=X'1100001111' WHERE seq=1",
    "DELETE FROM chunks WHERE seq=0",
    "UPDATE chunks SET seq=2 WHERE seq=1",
])
def test_corrupt_data_fails_read_and_full_verification(saved, change):
    path, root = saved
    with closing(sqlite3.connect(path)) as db:
        db.execute(change)
        db.commit()
    with history.History(path, root) as reader, pytest.raises(ValueError):
        reader.read("a")
    with pytest.raises(ValueError):
        history.verify(path, root)


@pytest.mark.parametrize("change", [
    "UPDATE objects SET size=5",
    "DELETE FROM assets WHERE name='b'",
    "UPDATE sessions SET outcome='{}'",
    "UPDATE sessions SET provenance='native'",
])
def test_anchor_rejects_altered_catalog_and_outcomes(saved, change):
    path, root = saved
    with closing(sqlite3.connect(path)) as db:
        db.execute(change)
        db.commit()
    with pytest.raises(ValueError, match="pin mismatch"):
        history.verify(path, root)
    with pytest.raises(ValueError, match="pin mismatch"):
        history.verify(path, None)


def _tiny(monkeypatch, destination):
    root = destination.parent
    archive = root / "source.zip"
    base = root / history._BASE
    base.mkdir(parents=True)

    def put(path, value):
        data = history._json(value).encode()
        if path.name.endswith(".gz"):
            data = gzip.compress(data, mtime=0)
        path.write_bytes(data)
        return sha256(data).hexdigest()

    with ZipFile(archive, "w") as z:
        z.writestr("scratch/head", b"head")
        z.writestr("scratch/unrelated", b"skip")
    members = [["scratch/head", 4, sha256(b"head").hexdigest()]]
    index = put(root / "manifest.json.gz", {"parts": [{"file": archive.name, "members": members}]})
    dates = [DAY, FOLLOWING]
    series = dict(session_rows=[[d, 1.5] for d in dates], book_cash=[[d, "0.01"] for d in dates],
                  lots=[[], []], usd=[1.5, 1.6], activity={}, measurements={})
    source = put(base / "series.json", series)
    receipt = dict(files_sha256={"series.json": source}, sources_sha256={},
                   history=dict(archive_eligibility_through=DAY, archive_manifest_sha256=index))
    monkeypatch.setattr(history, "_RECEIPT", put(base / "receipt.json", receipt))
    monkeypatch.setattr(history, "_inputs", lambda: {"scratch/head"})
    monkeypatch.setattr(history, "_research", lambda folder, r: {history._BASE + "/series.json": source})
    # Derive the tiny expected pin independently of the importer.
    contents = {"manifest.json.gz": (root / "manifest.json.gz").read_bytes(),
                history._BASE + "/series.json": (base / "series.json").read_bytes(),
                "scratch/head": b"head"}
    objects = sorted((sha256(v).hexdigest(), len(v)) for v in contents.values())
    assets = sorted((name, sha256(v).hexdigest()) for name, v in contents.items())
    sessions = [(day, kind, history._json(dict(session_row=[day, 1.5], book_cash="0.01",
                 lots=[], usd=usd, activity=None, measurements=None))) for day, kind, usd in (
                     (DAY, "archive_eligibility", 1.5), (FOLLOWING, "reconstructed", 1.6))]
    lines = ["testudo-offline-history/1", "SELECT sha,size FROM objects ORDER BY sha",
             *map(history._json, objects), "SELECT name,sha FROM assets ORDER BY name",
             *map(history._json, assets), "SELECT day,provenance,outcome FROM sessions ORDER BY day",
             *map(history._json, sessions), ""]
    return root, sha256("\n".join(lines).encode()).hexdigest()


def test_build_only_allowed_members_and_check_independent_series_pin(destination, monkeypatch):
    root, expected = _tiny(monkeypatch, destination)
    with pytest.raises(ValueError, match="Wrong input inventory"):
        history.build(destination, root, root)
    assert not destination.exists()
    monkeypatch.setattr(history, "ADOPTED", expected)
    pin = history.build(destination, root, root)
    history.verify(destination, pin)
    with history.History(destination, pin) as reader:
        assert reader.read("scratch/head") == b"head"
        assert reader.session(DAY)["provenance"] == "archive_eligibility"
        assert reader.session(FOLLOWING)["provenance"] == "reconstructed"
        assert reader.session(FOLLOWING)["outcome"]["book_cash"] == "0.01"
        with pytest.raises(KeyError):
            reader.read("scratch/unrelated")


def test_build_corrupt_sources_and_missing_inputs(destination, monkeypatch):
    root, expected = _tiny(monkeypatch, destination)
    monkeypatch.setattr(history, "_inputs", lambda: {"scratch/missing"})
    with pytest.raises(ValueError, match="missing required"):
        history.build(destination, root, root)
    (root / "manifest.json.gz").write_bytes(b"other")
    with pytest.raises(ValueError, match="Invalid descriptor"):
        history.build(destination, root, root)
    assert not destination.exists()


def test_offline_input_and_reference_coverage(monkeypatch):
    inputs = history._inputs()
    assert len(inputs) == 129
    assert sum("/observations-" in name for name in inputs) == 22
    assert "scratch/stocker-v3-formation-20261214/private/window2006.npz" in inputs
    receipt = "evidence-2016-v2/reconstruction-corrected/receipt.json"

    def metadata(root, name, digest):
        if name.endswith("as-of.json"):
            return [[None, None, "directory", None, None, None, "exchange"]]
        if name.endswith("receipts.json"):
            return [["stamp", None, None, "issuer"]]
        if name == receipt:
            return {"files": {"lots.csv": "seed"}}
        return {"chunk.gz": "chunk"}

    monkeypatch.setattr(history, "_metadata", metadata)
    refs = history._research(None, {"sources_sha256": {receipt: "input"}, "files_sha256": {}})
    assert refs["evidence-2016-v2/evidence-nasdaq/directory.txt.gz"] == "exchange"
    assert refs["evidence-2016-v2/wayback/stamp.json"] == "issuer"
    assert refs["evidence-2016-v2/reconstruction-corrected/lots.csv"] == "seed"
    assert refs["evidence-2016-v2/retrospective/chunk.gz"] == "chunk"
