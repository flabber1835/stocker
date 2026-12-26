"""Portable offline history using invented bytes, never the private archive."""

from contextlib import closing
from hashlib import sha256
from io import BytesIO
import sqlite3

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
