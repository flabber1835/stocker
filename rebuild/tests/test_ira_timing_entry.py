"""Only synthetic wire data and a stubbed measurement may enter the isolated test."""

import json
from pathlib import Path
from runpy import run_path
import sys

import pytest

from aegis_ira import entry, timing
from test_ira_entry import modules, packet


run_guest = run_path(str(Path(__file__).resolve().parents[1] / "aegis_timing" / "timing_entry.py"))["run"]
NAMES = ("observer.py", "session.py", "evidence.py", "timing.py")
HEADER = dict(expected="SYNTHETIC42", provider=dict(key="TimingFixture01", secret="TimingFixture02"))
BODY = b'{"assets":[{"symbol":"BIL"}],"deadline":100}'
RESULT = dict(calls=13, assets=1, rows1=14560, rows2=14560, setup_ms=310, first_ms=800, second_ms=901,
              clock_ms=301, read_ms=2000, total_ms=2309, passed=True)


@pytest.fixture(autouse=True)
def guest(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path[:])
    monkeypatch.setitem(sys.modules, "__main__", entry)
    monkeypatch.setattr(timing, "measure", lambda *_: pytest.fail("unexpected measurement"))


def message(names=NAMES, header=HEADER, body=BODY, extra=b""):
    return packet(header, modules(*names), len(body).to_bytes(4) + body + extra)


@pytest.mark.parametrize("result", [
    RESULT, dict(RESULT, read_ms=2001, total_ms=2311, passed=False),
    dict(RESULT, read_ms=2002, total_ms=2312, passed=False), {"conflict": True},
])
def test_held_timing_guest_only_exports_counters_or_conflict(tmp_path, monkeypatch, result):
    observed = []

    def measure(provider, expected, model):
        observed.append((provider, expected, model))
        return result

    monkeypatch.setattr(timing, "measure", measure)
    output = run_guest(tmp_path, "session", message())
    assert observed == [(HEADER["provider"], HEADER["expected"], json.loads(BODY))]
    assert output == result
    files = sorted(p for p in tmp_path.rglob("*") if p.is_file())
    assert sorted(p.name for p in files) == sorted(NAMES)
    for value in (HEADER["expected"], *HEADER["provider"].values()):
        assert value not in json.dumps(output)
        assert all(value.encode() not in p.read_bytes() for p in files)


@pytest.mark.parametrize("mode,options", [
    ("project", {}), ("opening", {}), ("observe", {}), ("session", {"extra": b"x"}),
    ("session", {"names": NAMES[:-1]}), ("session", {"names": (*NAMES, "broker.py")}),
    ("session", {"header": dict(HEADER, owner=True)}), ("session", {"header": {}}),
    ("session", {"body": b'{"assets":[],"assets":[1]}'}), ("session", {"body": b" " * 8193}),
])
def test_reject_invalid_packets_before_measurement(tmp_path, mode, options):
    with pytest.raises(ValueError):
        run_guest(tmp_path, mode, message(**options))


@pytest.mark.parametrize("change", [
    dict(calls=14), dict(assets=2), dict(rows1=0, rows2=0), dict(rows1=100001, rows2=100001),
    dict(rows2=14561), dict(first_ms=True), dict(second_ms=0), dict(clock_ms=301.0),
    dict(setup_ms=0, total_ms=2000), dict(setup_ms=63001, total_ms=65001),
    dict(read_ms=1999, total_ms=2309), dict(read_ms=2003, total_ms=2313, passed=False),
    dict(total_ms=2308), dict(total_ms=2311), dict(read_ms=2001, total_ms=2311),
    dict(passed=False), dict(passed=1), dict(cash="unwanted"), dict(conflict=True),
])
def test_block_unexpected_guest_outputs(tmp_path, monkeypatch, change):
    monkeypatch.setattr(timing, "measure", lambda *_: RESULT | change)
    with pytest.raises(ValueError, match="^Observation blocked$"):
        run_guest(tmp_path, "session", message())


@pytest.mark.parametrize("result", [
    {"passed": True, **RESULT},
    {k: v for k, v in dict(RESULT, total_ms=2000).items() if k not in ("setup_ms", "read_ms")},
])
def test_reject_reordered_or_legacy_report(tmp_path, monkeypatch, result):
    monkeypatch.setattr(timing, "measure", lambda *_: result)
    with pytest.raises(ValueError, match="^Observation blocked$"):
        run_guest(tmp_path, "session", message())
