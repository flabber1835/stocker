from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import recovery, shadow_host
from stocker_batch import rc1_report
from test_dashboard import DAY, sample


def check(root, instant, mode="watch"):
    return shadow_host.refresh(root, {"STOCKER_PLANNING_DSN": "private"}, mode,
                               now=datetime.fromisoformat(instant))


def test_success_refreshes_page_and_watch_replaces_stale_content(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    report = Mock(return_value=sample())
    monkeypatch.setattr(rc1_report, "report", report)
    stamp = "2026-12-08T21:21:00Z"
    assert check(tmp_path, stamp, "publish") == 0
    report.assert_called_once_with("private", DAY)
    path = tmp_path / "dashboard.html"
    assert path.stat().st_mode & 0o777 == 0o600
    original = path.read_text()
    assert "55%" in original and 'http-equiv="refresh"' in original
    assert "private" not in original and "<script" not in original
    assert check(tmp_path, "2026-12-08T22:05:00Z") == 0
    path.write_text("out of date")
    assert check(tmp_path, "2026-12-09T15:00:00Z") == 1
    assert path.read_text() == original
    assert check(tmp_path, "2026-12-09T22:05:00Z") == 1
    assert "Snapshot unavailable" in path.read_text() and "55%" not in path.read_text()


def test_issuer_warning_is_visible_without_masking_a_stale_dashboard(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setattr(rc1_report, "report", Mock(return_value=sample()))
    assert check(tmp_path, "2026-12-08T21:21:00Z", "publish") == 0
    path = tmp_path / "dashboard.html"
    original = path.read_bytes()
    warning = tmp_path / "issuer-warning"
    warning.write_text("sensitive detail")
    watched = "2026-12-08T22:05:00Z"
    assert check(tmp_path, watched) == 0
    assert "issuer reference needs review" in path.read_text() and "sensitive detail" not in path.read_text()
    path.write_text("stale")
    assert check(tmp_path, watched) == 1
    assert "issuer reference needs review" in path.read_text() and warning.exists()
    warning.unlink()
    assert check(tmp_path, watched) == 0 and path.read_bytes() == original


@pytest.mark.parametrize("stamp,expected", [
    ("2026-12-12T03:00:00Z", "2026-12-11"),
    ("2026-12-25T22:05:00Z", "2026-12-24"),
    ("2026-03-09T21:05:00Z", "2026-03-09"),
    ("2026-12-14T17:00:00Z", "2026-12-11"),
])
def test_missed_run_never_uses_the_wrong_date(tmp_path, monkeypatch, stamp, expected):
    tmp_path.chmod(0o700)
    report = Mock(return_value={})
    monkeypatch.setattr(rc1_report, "report", report)
    assert check(tmp_path, stamp) == 1
    assert str(report.call_args.args[1]) == expected


def test_no_false_alarm_or_symlink_write(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    report = Mock(return_value=sample())
    monkeypatch.setattr(rc1_report, "report", report)
    assert check(tmp_path, "2026-12-08T21:30:00Z") == 0
    report.assert_not_called()
    other = tmp_path / "unrelated"
    other.write_text("untouched")
    (tmp_path / "dashboard.html").symlink_to(other)
    assert check(tmp_path, "2026-12-08T22:05:00Z") == 1
    assert other.read_text() == "untouched"


def test_watch_runs_without_market_environment():
    units = Path(__file__).resolve().parents[1] / "deploy/rc1-shadow"
    timer = (units / "stocker-rc1-watch.timer").read_text()
    assert "17:05:00 America/New_York" in timer and "OnStartupSec=" in timer
    service = (units / "stocker-rc1-watch.service").read_text()
    assert "shadow_host.py watch " in service and "OnFailure=stocker-rc1-alert.service" in service
    after, = (line.split("=", 1)[1].split() for line in service.splitlines() if line.startswith("After="))
    assert {"stocker-rc1-replay.service", "stocker-rc1-shadow.service"} <= set(after)


@pytest.fixture
def replay(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    env = dict(STOCKER_PLANNING_DSN="private", STOCKER_RC1_DIRECTORY=str(tmp_path / "captures"),
               STOCKER_RC1_SHADOW_ACCOUNT="00000000-0000-0000-0000-000000000001")
    monkeypatch.setattr(shadow_host, "inspect", Mock(return_value=(env, "pin")))
    journal = Mock()
    monkeypatch.setattr(recovery.rc1_restart, "recover", journal)
    report = Mock()
    monkeypatch.setattr(rc1_report, "report", report)
    args = SimpleNamespace(command="replay", state=tmp_path, revision="a"*40, pin="pin")
    return args, journal, report


@pytest.mark.parametrize("stamp,day,opening,count", [
    ("2026-12-08T22:01:00Z", "2026-12-08", "2026-12-09", 4),
    ("2026-12-09T13:10:00Z", "2026-12-08", "2026-12-09", 0),
    ("2026-12-12T18:00:00Z", "2026-12-11", "2026-12-14", 1),
    ("2026-11-27T18:15:00Z", "2026-11-27", "2026-11-30", 1),
])
def test_replay_publishes_recovered_session_before_watch(replay, stamp, day, opening, count):
    args, journal, report = replay
    journal.return_value = dict(status="ready", last_verified=day, pending=0, replayed=count)
    report.return_value = sample() | dict(session=day, opening=opening)
    assert recovery.command(args, datetime.fromisoformat(stamp)) == journal.return_value
    assert journal.call_args.kwargs["apply"] is True
    report.assert_called_once_with("private", date.fromisoformat(day))
    page = args.state / "dashboard.html"
    saved = page.read_bytes()
    assert b"55%" in saved
    assert check(args.state, stamp) == 0
    assert page.read_bytes() == saved


def test_assessment_and_blocked_or_inconsistent_replay_never_publish(replay):
    args, journal, report = replay
    now = datetime.fromisoformat("2026-12-08T22:01:00Z")
    args.command = "assess"
    journal.return_value = dict(status="ready", last_verified="2026-12-07", pending=1, replayed=0)
    assert recovery.command(args, now) == journal.return_value
    assert journal.call_args.kwargs["apply"] is False
    args.command = "replay"
    assert recovery.command(args, now)["status"] == "blocked"
    journal.return_value = dict(status="blocked", reason="RC1_DAILY_INVALID", replayed=2)
    assert recovery.command(args, now) == journal.return_value
    report.assert_not_called()
    assert not (args.state / "dashboard.html").exists()


@pytest.mark.parametrize("failure", ["read", "write"])
def test_dashboard_failure_preserves_completed_replay(replay, monkeypatch, failure):
    args, journal, report = replay
    journal.return_value = dict(status="ready", last_verified=str(DAY), pending=0, replayed=3)
    report.return_value = sample()
    if failure == "read":
        report.side_effect = RuntimeError("private details")
    else:
        monkeypatch.setattr(shadow_host.os, "replace", Mock(side_effect=OSError("private details")))
    result = recovery.command(args, datetime.fromisoformat("2026-12-08T22:01:00Z"))
    assert result == dict(status="attention", reason="RC1_DASHBOARD_FAILED", last_verified=str(DAY),
                          pending=0, replayed=3)
    if failure == "read":
        assert "Snapshot unavailable" in (args.state / "dashboard.html").read_text()
