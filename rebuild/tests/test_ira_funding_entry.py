"""Exercise the two funding guests with dummy private data and no transport."""
import json
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import stocker_batch

from aegis_funding import funding_entry
from aegis_ira import entry, funding, sizing
from test_ira_entry import modules, packet


ONLINE = ("observer.py", "session.py", "evidence.py", "funding.py")
OFFLINE = ("sizing.py",)
OWNER = {"cash": "7001.23"}
HEADER = dict(owner=OWNER, provider={"key": "private-test-only"}, expected="00001000")


@pytest.fixture(autouse=True)
def guest(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path[:])
    monkeypatch.setitem(sys.modules, "__main__", entry)


def message(names, header, extra=b"", body=b'{"deadline":1}'):
    return packet(header, modules(*names), len(body).to_bytes(4) + body + extra)


@pytest.mark.parametrize("online", [True, False])
def test_disjoint_packets_preserve_redaction(tmp_path, monkeypatch, online):
    def size(model, cash):
        assert cash == Decimal(OWNER["cash"]) and model == {"deadline": 1}
        return dict(funding="illustrated", equities=19, sleeve=True)

    def compare(provider, expected, owner, model):
        assert provider == HEADER["provider"] and expected == HEADER["expected"]
        assert owner == OWNER and model == {"deadline": 1}
        return dict(matched=True, missing=6, window="preopen")

    monkeypatch.setattr(funding, "compare", compare)
    monkeypatch.setattr(sizing, "rehearse", size)
    mode, names, data = ("session", ONLINE, HEADER) if online else ("project", OFFLINE, OWNER)
    result = funding_entry.run(tmp_path, mode, message(names, data))
    assert result == (dict(matched=True, missing=6, window="preopen") if online else
                      dict(funding="illustrated", equities=19, sleeve=True))
    assert {p.name for p in tmp_path.rglob("*.py")} == set(names)
    for value in (OWNER["cash"], HEADER["expected"], HEADER["provider"]["key"]):
        assert value not in json.dumps(result)
        assert all(value.encode() not in p.read_bytes() for p in tmp_path.rglob("*.py"))


@pytest.mark.parametrize("mode,names,header,extra", [
    ("opening", ONLINE, HEADER, b""), ("project", ONLINE, OWNER, b""),
    ("session", OFFLINE, HEADER, b""), ("session", ONLINE, HEADER, b"x"),
    ("project", OFFLINE, HEADER, b""), ("session", ONLINE, OWNER, b""),
    ("session", ONLINE + OFFLINE, HEADER, b""), ("session", ONLINE[:-1], HEADER, b""),
    ("project", OFFLINE, dict(cash="00.05"), b""), ("project", OFFLINE, dict(cash=111), b""),
    ("project", OFFLINE, dict(cash="0.00"), b""),
])
def test_malformed_packets_stop_before_read(tmp_path, monkeypatch, mode, names, header, extra):
    monkeypatch.setattr(funding, "compare", lambda *_: pytest.fail("unexpected comparison"))
    monkeypatch.setattr(sizing, "rehearse", lambda *_: pytest.fail("unexpected sizing"))
    with pytest.raises(ValueError):
        funding_entry.run(tmp_path, mode, message(names, header, extra))


@pytest.mark.parametrize("result", [dict(conflict=True), dict(conflict=True, account="bad"),
                                    dict(matched=True, window="opening", missing=False),
                                    dict(matched=True, window="opening", missing=1)])
def test_only_redacted_conflict_crosses_boundary(tmp_path, monkeypatch, result):
    monkeypatch.setattr(funding, "compare", lambda *_: result)
    if result == {"conflict": True}:
        assert funding_entry.run(tmp_path, "session", message(ONLINE, HEADER)) == result
    else:
        with pytest.raises(ValueError):
            funding_entry.run(tmp_path, "session", message(ONLINE, HEADER))


def test_insufficient_basket_cannot_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(sizing, "rehearse", lambda *_: dict(funding="insufficient", equities=0, sleeve=False))
    with pytest.raises(ValueError):
        funding_entry.run(tmp_path, "project", message(OFFLINE, OWNER))


def _isolated_guest(tmp_path, checks, *args):
    # Compose the real 5.9 entry and the one-use handler in a clean interpreter.
    source = Path(entry.__file__).read_text(encoding="utf8").split('if __name__ == "__main__":')[0]
    source += Path(funding_entry.__file__).read_text(encoding="utf8") + """

def offline(event, args):
    if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn", "os.system")):
        raise PermissionError("offline funding test")

sys.addaudithook(offline)
sys.path.insert(0, sys.argv[1])
"""
    support = Path(next(iter(stocker_batch.__path__))).resolve().parent
    subprocess.run([sys.executable, "-IB", "-c", source + checks, str(support), *args], cwd=tmp_path, check=True,
                   timeout=75, env={"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
                                    "HOME": str(tmp_path), "TMPDIR": str(tmp_path)})


def test_isolated_funding_account_requires_the_four_wire_modules(tmp_path):
    from test_ira_evidence import Fixture
    from test_ira_observer import DUMMY, NUMBER

    sample = Fixture()
    sample.model["deadline"] = sample.now + 65_000
    owner = {k: sample.model[k] for k in ("close", "next", "lineage", "shared_sha256")}
    owner.update(cash="753.21", settled=True, clear=True, confirmed=sample.now - 10_000)
    header = dict(owner=owner, provider=DUMMY, expected=NUMBER)
    for name, files in (("missing", tuple(x for x in ONLINE if x != "session.py")), ("complete", ONLINE)):
        (tmp_path / name).write_bytes(message(files, header, body=json.dumps(sample.model).encode()).getvalue())
    _isolated_guest(tmp_path, """
import http.client
import ssl
import time

root = Path.cwd()
(root / "incomplete").mkdir(mode=0o700)
with (root / "missing").open("rb") as pipe:
    try:
        run(root / "incomplete", "session", pipe)
    except ValueError as exc:
        assert str(exc) == "Observation blocked"
    else:
        raise AssertionError("accepted missing session module")
assert "aegis_ira" not in sys.modules

def connect(host, **options):
    # Only load the broker double after all account imports have resolved.
    sys.path.append(str(Path(sys.argv[1]) / "tests"))
    from test_ira_evidence import Fixture
    case = Fixture()
    for row in case.first, case.last:
        row.update(cash="753.21", equity="753.21", buying_power="753.21")
    return case.connect(host, **options)

time.time_ns = lambda: int(sys.argv[2]) * 1_000_000
ssl.SSLContext.load_default_certs = lambda self: None
http.client.HTTPSConnection = connect
with (root / "complete").open("rb") as pipe:
    report = run(root, "session", pipe)
assert report == dict(matched=True, missing=0, window="opening")
loaded = {Path(m.__file__) for k, m in sys.modules.items() if k.startswith("aegis_ira.")}
assert loaded == {root / "aegis_ira" / name for name in json.loads(sys.argv[3])}
""", str(sample.now), json.dumps(ONLINE))


def test_isolated_funding_guest_uses_the_packaged_rounding_reserve(tmp_path, monkeypatch):
    """A cached development import must never stand in for the module on the wire."""
    import test_ira_mandate as mandate
    from test_ira_sizing import model

    monkeypatch.setattr(mandate, "NAMES", tuple("ABCDEFGHIJKLMNOPQRST"))

    def basket(spare):
        data, _ = mandate.model(date(2026, 12, 31), mandate.FIRST, 100, "a", "b")
        data["portfolio"]["book"]["cash"] = "1000" if spare else "0"
        data.update(target="1", nav="21000" if spare else "20000")
        return data

    cases = [(basket(False), "125000.00", 20), (basket(True), "125000.00", 20),
             (model(1., full=True), "6.00", 2), (model(1., full=True, swap=True), "6.00", 0),
             (model(1., full=True), "1.99", 0)]
    for i, (data, cash, _) in enumerate(cases):
        (tmp_path / str(i)).write_bytes(message(OFFLINE, dict(cash=cash), body=json.dumps(data).encode()).getvalue())

    _isolated_guest(tmp_path, """
for i, count in enumerate(json.loads(sys.argv[2])):
    root = Path.cwd() / ("guest-" + str(i))
    root.mkdir(mode=0o700)
    assert "aegis_ira.sizing" not in sys.modules
    paths = sys.path[:]
    with Path(str(i)).open("rb") as pipe:
        try:
            result = run(root, "project", pipe)
        except ValueError as exc:
            assert not count and str(exc) == "Observation blocked"
        else:
            assert count and result == dict(funding="illustrated", equities=count, sleeve=False)
    path = root / "aegis_ira/sizing.py"
    assert Path(sys.modules.pop("aegis_ira.sizing").__file__) == path
    assert set(root.rglob("*.py")) == {path}
    sys.modules.pop("aegis_ira")
    sys.path[:] = paths
""", json.dumps([count for _, _, count in cases]))
    for i in range(len(cases)):
        assert (tmp_path / f"guest-{i}/aegis_ira/sizing.py").read_bytes() == Path(sizing.__file__).read_bytes()
