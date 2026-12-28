"""Cold seed assembly from synthetic market evidence only."""

from datetime import timedelta
import gzip
from types import SimpleNamespace as NS
from zipfile import ZipFile

import pytest

from deploy import aegis_cold_seed as seed
from stocker_batch import aegis_journal as log


@pytest.fixture
def cutoff(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    location = tmp_path / "shadow-2016"
    location.mkdir()
    log.write(location / "identity.json", log.encode(dict(origin="x", candidate="y", seed="unused")))
    monkeypatch.setattr(seed.daily, "RESEARCH", tmp_path)
    db = NS(autocommit=True, read_only=True, server="on")

    def execute(query):
        assert query == "SHOW transaction_read_only"
        return NS(fetchone=lambda: (db.server,))

    db.execute = execute
    book = NS(session=seed.daily.FIRST)
    actions = b"reviewed terms"
    saved = NS(tip=NS(state=NS(portfolio=NS(book=book))), boundary=actions, links=b"links")

    def read(connection, **kw):
        assert connection is db and kw == dict(origin="x", candidate="y", compact=True)
        return saved

    links = {i: NS(asset=NS(ticker=f"T{i}"), cusip=f"C{i}" if i else None) for i in (2, 1, 0)}
    codes = b'{"1":["T1","C1"],"2":["T2","C2"]}'
    monkeypatch.setattr(seed.testudo_roll, "read", read)
    monkeypatch.setattr(seed.testudo_roll, "_LINKS", NS(validate_json=lambda raw: links))
    monkeypatch.setattr(seed, "IDENTIFIERS", log.digest(codes))
    monkeypatch.setattr(seed, "ACTIONS", log.digest(actions))
    return NS(db=db, root=tmp_path / "evidence", book=book, saved=saved, links=links, codes=codes)


def test_capture_only_sorted_identifiers_and_action_terms(cutoff):
    x = cutoff
    assert seed.capture(x.root, x.db) == dict(identifiers=seed.IDENTIFIERS, actions=seed.ACTIONS)
    assert sorted(p.name for p in x.root.iterdir()) == ["identifiers.json", "initial-actions.json"]
    assert log.read(x.root / "identifiers.json") == x.codes
    assert log.read(x.root / "initial-actions.json") == x.saved.boundary
    with pytest.raises(ValueError):
        seed.capture(x.root, x.db)


@pytest.mark.parametrize("fault", ["autocommit", "read_only", "server", "day", "actions", "identifier", "mode"])
def test_capture_fails_before_publication(cutoff, fault):
    x = cutoff
    if fault in ("autocommit", "read_only"):
        setattr(x.db, fault, False)
    elif fault == "server":
        x.db.server = "off"
    elif fault == "day":
        x.book.session += timedelta(days=1)
    elif fault == "actions":
        x.saved.boundary = b"altered"
    elif fault == "identifier":
        x.links[1].cusip = "changed"
    else:
        x.root.parent.chmod(0o755)
    with pytest.raises(ValueError):
        seed.capture(x.root, x.db)
    assert not x.root.exists()


def test_input_size_after_decompression_and_ambiguous_json(tmp_path):
    path = tmp_path / "inputs.gz"
    path.write_bytes(gzip.compress(log.encode({"item": "x" * 1000})))
    assert path.stat().st_size < 100
    with pytest.raises(ValueError):
        seed._load(path, 100)
    assert seed._load(path, 1200) == {"item": "x" * 1000}
    path.write_bytes(gzip.compress(b'{"n":1,"n":2}'))
    with pytest.raises(ValueError, match="duplicate"):
        seed._load(path, 100)
    link = tmp_path / "link.json"
    link.symlink_to(path)
    with pytest.raises(ValueError, match="portfolio evidence"):
        seed._load(link, 100)


def test_pack_retains_reviewed_layout_and_never_discards_a_pending_right(monkeypatch):
    portfolio = NS(book=NS(pending=()), model_dump=lambda **kw: {"book": {"cash": "10"}})
    state = dict(books={"main": portfolio}, x=42)
    raw = b'{"x":42,"books":{"main":{"book":{"cash":"10","pending":[]}}}}'
    compressed = bytearray(gzip.compress(raw, compresslevel=4, mtime=0))
    compressed[9] = 10
    monkeypatch.setattr(seed, "RAW", log.digest(raw))
    monkeypatch.setattr(seed, "SEED", log.digest(compressed))
    assert seed._pack(state) == bytes(compressed)
    portfolio.book.pending = ("right",)
    with pytest.raises(ValueError):
        seed._pack(state)
    portfolio.book.pending = ()
    monkeypatch.setattr(seed, "SEED", "0" * 64)
    with pytest.raises(ValueError):
        seed._pack(state)


@pytest.fixture
def case(tmp_path, monkeypatch):
    epoch = tmp_path / "epoch"
    evidence = tmp_path / "evidence"
    epoch.mkdir()
    evidence.mkdir(mode=0o700)
    evidence.chmod(0o700)
    snapshot = tmp_path / "frozen.zip"
    with ZipFile(snapshot, "w") as z:
        z.writestr("inputs/benchmark-raw.csv", "spy_level\n" + "".join(f"{i}\n" for i in range(1, 255)))
    boundary = dict(profile="aegis-daily/1", session=str(seed.daily.FIRST), release=seed.aegis_max.FROZEN,
                    books=dict.fromkeys([seed.books.MAIN, *map(str, range(62))], {}))
    assets = {str(i): dict(ticker=f"T{i}", raw=10., scale=2., closes=[20.]) for i in range(5888)}
    codes = log.encode({str(i): [f"T{i}", f"C{i}"] for i in range(862)})
    expected = {str(i): [0, 0, float(i)] for i in range(1972)}
    terms = b"terms"
    log.write(evidence / "identifiers.json", codes)
    log.write(evidence / "initial-actions.json", terms)
    monkeypatch.setattr(seed, "IDENTIFIERS", log.digest(codes))
    monkeypatch.setattr(seed, "ACTIONS", log.digest(terms))
    controller = object()
    monkeypatch.setattr(seed.aegis_max, "checked", lambda p: (controller, NS(session=seed.daily.FIRST)))
    monkeypatch.setattr(seed.aegis_market, "seed", lambda rows: NS(model_dump=lambda **kw: {"count": len(rows)}))
    portfolio = NS(book=NS(history=[NS(order=("leader",))]))
    monkeypatch.setattr(seed.testudo, "Portfolio", NS(model_validate_json=lambda raw: portfolio))
    monkeypatch.setattr(seed.books, "validate", lambda state, c: c is controller or pytest.fail("controller"))
    ranked = {str(i): NS(signals=NS(score=float(i))) for i in range(1972)}
    monkeypatch.setattr(seed.books, "ranked", lambda rows, session: ranked)
    monkeypatch.setattr(seed.ranking, "durable_leadership", lambda rows: ("leader",))
    monkeypatch.setattr(seed, "_pack", lambda state: state)

    def build():
        (epoch / "boundary.json").write_bytes(log.encode(boundary))
        (epoch / "assets.json.gz").write_bytes(gzip.compress(log.encode(assets)))
        (epoch / "ranks.json").write_bytes(log.encode(expected))
        return seed.build(epoch, snapshot, evidence)

    return NS(build=build, boundary=boundary, assets=assets, expected=expected, ranked=ranked, evidence=evidence)


def test_fresh_boundary_enrichment(case):
    state, actions = case.build()
    assert actions == b"terms" and state["context"] == {"count": 254}
    assert state["spy"] == list(range(2, 255)) and len(state["books"]) == 63
    assert state["assets"]["861"]["cusip"] == "C861" and "cusip" not in state["assets"]["862"]


@pytest.mark.parametrize("fault", ["release", "book", "price", "ticker", "cusip", "score", "rank",
                                   "leader", "identifiers.json", "initial-actions.json", "scale", "absent"])
def test_unverified_inputs_never_reach_pack(case, fault, monkeypatch):
    monkeypatch.setattr(seed, "_pack", lambda state: pytest.fail("unverified data reached serialization"))
    if fault == "release":
        case.boundary["release"] = "wrong"
    elif fault == "book":
        case.boundary["books"].pop("0")
    elif fault == "price":
        case.assets.pop("1000")
    elif fault == "scale":
        case.assets["5000"]["scale"] *= 2
    elif fault == "absent":
        case.assets["5000"]["raw"] = None
    elif fault == "ticker":
        case.assets["1"]["ticker"] = "different"
    elif fault == "cusip":
        case.assets["1"]["cusip"] = "C1"
    elif fault == "score":
        case.expected["0"][2] += 1e-8
    elif fault == "rank":
        case.ranked.pop("0")
    elif fault == "leader":
        monkeypatch.setattr(seed.ranking, "durable_leadership", lambda rows: ("changed",))
    else:
        (case.evidence / fault).write_bytes(b"changed")
    with pytest.raises(ValueError):
        case.build()
