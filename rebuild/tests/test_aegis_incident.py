"""No real account, installed directory, service or network."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from deploy import aegis_daily as daily, aegis_incident as incident, aegis_paper_host as host
from test_aegis_paper_host import install, REV, START


@pytest.mark.parametrize("worker,result,expected", [
    ("preflight", dict(status="blocked", reason="AEGIS_PREDECESSOR_UNPROVEN"), "blocked"),
    ("opening", dict(status="blocked", purchases=5, filled=2), "partial"),
    ("opening", dict(status="unknown", unknown_orders=1), "unknown"),
    ("opening", dict(status="verified", unknown_orders=1), "unknown"),
    ("opening", dict(status="verified", purchases=2, filled=1), "unknown"),
    ("recover", dict(status="reconciled", sales=3, filled=2), "partial"),
])
def test_stop_before_another_opening(install, monkeypatch, worker, result, expected):
    action = "open" if worker == "opening" else worker
    monkeypatch.setattr(host.paper, worker, Mock(return_value=dict(result, private="private")))
    report = host.run(action, REV, install.pin)
    assert report["status"] == expected
    marker = host.timer.BASE / "max-incident.json"
    raw = marker.read_bytes()
    event = json.loads(raw)
    assert event["worker"] == action and event["revision"] == REV and event["report"] == report
    assert report["opening"] == START and b"private" not in raw and marker.stat().st_mode == 0o100600
    assert datetime.fromisoformat(event["observed"]).tzinfo == timezone.utc
    # A new invocation cannot bypass the stop or overwrite the evidence.
    monkeypatch.setattr(host.paper, "opening", Mock(side_effect=AssertionError))
    before = list(install.observed)
    assert host.run("open", REV, install.pin)["status"] == "blocked"
    assert install.observed == before and marker.read_bytes() == raw
    assert not (install.work / "HOLD").exists()


@pytest.mark.parametrize("reason", ["PAPER_BROKER_UNAVAILABLE", "AEGIS_WINDOW_CLOSED", "RC1_OPENING_BUSY"])
def test_preflight_unavailable_and_delayed_close_stay_retryable(install, monkeypatch, reason):
    attention = host.timer.BASE / "research/max-state/ATTENTION"
    attention.parent.mkdir(parents=True)
    attention.touch()
    assert host.run("preflight", REV, install.pin)["status"] == "blocked"
    assert not install.observed
    attention.unlink()
    with monkeypatch.context() as patch:
        patch.setattr(host.source, "locked", Mock(side_effect=BlockingIOError))
        assert host.run("preflight", REV, install.pin)["status"] == "blocked"
    monkeypatch.setattr(host.paper, "preflight", Mock(side_effect=[
        host.PaperReadBlocked(reason), dict(status="ready")]))
    assert host.run("preflight", REV, install.pin)["status"] == "blocked"
    assert host.run("preflight", REV, install.pin)["status"] == "ready"
    assert not incident.held(host.timer.BASE)


def test_failed_source_verification_blocks_dispatch_before_account_access(install, monkeypatch):
    monkeypatch.setattr(host.source, "locked", Mock(side_effect=ValueError("private details")))
    result = host.run("preflight", REV, install.pin)
    assert result == dict(status="blocked", reason="AEGIS_SOURCE_HELD")
    assert incident.held(host.timer.BASE) and not install.observed
    assert b"private" not in (host.timer.BASE / "max-incident.json").read_bytes()
    assert host.run("open", REV, install.pin)["status"] == "blocked"
    host.source.locked.assert_called_once()


def test_no_latch_for_an_offline_check(install, monkeypatch):
    monkeypatch.setattr(host.rc1_approval, "_journal", lambda *args: (True,))
    assert host.run("check", REV, install.pin)["status"] == "blocked"
    assert not incident.held(host.timer.BASE)


@pytest.mark.parametrize("error", [daily.AwaitingClose(), daily.aegis_context.SourceUnavailable()])
def test_unavailable_close_retains_attention_without_permanent_stop(error, tmp_path, monkeypatch):
    monkeypatch.setattr(daily, "BASE", tmp_path)
    monkeypatch.setattr(daily, "WORK", tmp_path)
    monkeypatch.setattr(daily, "_guard", lambda: None)
    monkeypatch.setattr(daily, "_active", Mock(side_effect=error))
    daily.ledger.write(tmp_path / ".writer.lock", b"")
    assert daily.main("close") == 1
    assert (tmp_path / "ATTENTION").is_file() and not incident.held(tmp_path)


def test_failed_incident_write_preserves_daily_diagnostic(tmp_path, monkeypatch):
    monkeypatch.setattr(daily, "BASE", tmp_path)
    monkeypatch.setattr(daily, "WORK", tmp_path)
    monkeypatch.setattr(daily, "_guard", lambda: None)
    monkeypatch.setattr(daily, "_active", Mock(side_effect=ValueError))
    monkeypatch.setattr(incident, "record", Mock(side_effect=OSError))
    daily.ledger.write(tmp_path / ".writer.lock", b"")
    assert daily.main("close") == 1
    assert (tmp_path / "ATTENTION").is_file()


def test_competing_reports_and_independent_manual_hold(tmp_path):
    manual = tmp_path / "paper-state/HOLD"
    manual.parent.mkdir()
    manual.write_bytes(b"owner")

    def trip(n):
        incident.record(tmp_path, "open", REV, dict(status="partial", filled=n))

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(trip, range(10)))
    marker = tmp_path / "max-incident.json"
    raw = marker.read_bytes()
    assert json.loads(raw)["report"]["filled"] in range(10)
    trip(99)
    assert marker.read_bytes() == raw and manual.read_bytes() == b"owner"
    marker.rename(tmp_path / "reviewed.json")
    assert incident.held(tmp_path)


def test_failed_flush_still_blocks_and_preserves_unknown(install, monkeypatch):
    monkeypatch.setattr(host.paper, "opening", Mock(return_value=dict(status="unknown", unknown_orders=1)))
    monkeypatch.setattr(incident.os, "fsync", Mock(side_effect=OSError("private")))
    assert host.run("open", REV, install.pin) == dict(
        status="unknown", unknown_orders=1, opening=START, reason="AEGIS_INCIDENT_WRITE_FAILED")
    assert (host.timer.BASE / "max-incident.json").read_bytes() == b""
    assert host.run("open", REV, install.pin)["status"] == "blocked"


def test_uncertain_stop_and_nonregular_entry_fail_closed(tmp_path, monkeypatch):
    path = tmp_path / "max-incident.json"
    assert not incident.held(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", Mock(side_effect=PermissionError))
        assert incident.held(tmp_path)
    path.mkdir()
    incident.record(tmp_path, "open", REV, dict(status="unknown"))
    assert path.is_dir() and incident.held(tmp_path)
