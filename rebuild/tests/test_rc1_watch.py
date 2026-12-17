from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from deploy import shadow_host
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
