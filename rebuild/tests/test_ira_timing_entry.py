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
RESULT = dict(calls=3, assets=1, rows1=14560, rows2=14560, gzip=True,
              setup_ms=240, account_ms=110, headers1_ms=90, body1_ms=750, validate1_ms=50,
              headers2_ms=100, body2_ms=230, validate2_ms=70,
              bytes1=4532000, bytes2=943200, decoded2=4532300, total_ms=1640)


@pytest.fixture(autouse=True)
def guest(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path[:])
    monkeypatch.setitem(sys.modules, "__main__", entry)
    monkeypatch.setattr(timing, "directory_probe", lambda *_: pytest.fail("unexpected measurement"))


def message(names=NAMES, header=HEADER, body=BODY, extra=b""):
    return packet(header, modules(*names), len(body).to_bytes(4) + body + extra)


@pytest.mark.parametrize("result", [
    RESULT, dict(RESULT, gzip=False, bytes2=RESULT["decoded2"], total_ms=1633),
    dict(RESULT, setup_ms=58600, total_ms=60000, decoded2=9999999), {"conflict": True},
])
def test_held_timing_guest_only_exports_counters_or_conflict(tmp_path, monkeypatch, result):
    observed = []

    def probe(provider, expected, model):
        observed.append((provider, expected, model))
        return result

    monkeypatch.setattr(timing, "directory_probe", probe)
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
    dict(calls=13), dict(assets=2), dict(rows1=0, rows2=0), dict(rows1=100001, rows2=100001),
    dict(rows2=14561), dict(gzip=1), dict(gzip=False), dict(bytes1=0), dict(bytes2=True),
    dict(bytes1=10000000), dict(bytes2=10000000), dict(decoded2=10000000), dict(decoded2=0),
    dict(setup_ms=0, total_ms=1400), dict(setup_ms=58601, total_ms=60001),
    dict(validate2_ms=70.0), dict(assets=True), dict(total_ms=1632), dict(total_ms=1641),
    dict(passed=False), dict(cash="unwanted"), dict(conflict=True),
])
def test_block_unexpected_guest_outputs(tmp_path, monkeypatch, change):
    monkeypatch.setattr(timing, "directory_probe", lambda *_: RESULT | change)
    with pytest.raises(ValueError, match="^Observation blocked$"):
        run_guest(tmp_path, "session", message())


@pytest.mark.parametrize("result", [
    {"gzip": True, **RESULT}, {k: v for k, v in RESULT.items() if k != "bytes1"},
    dict(calls=13, assets=1, rows1=14560, rows2=14560, setup_ms=310, first_ms=800,
         second_ms=901, clock_ms=301, read_ms=2000, total_ms=2309, passed=True),
])
def test_reject_reordered_or_legacy_report(tmp_path, monkeypatch, result):
    monkeypatch.setattr(timing, "directory_probe", lambda *_: result)
    with pytest.raises(ValueError, match="^Observation blocked$"):
        run_guest(tmp_path, "session", message())
