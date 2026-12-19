from datetime import datetime
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_rehearsal as replay


@pytest.mark.parametrize("stamp, status", [
    ("2026-11-26T23:00:00Z", "skipped"),       # Thanksgiving
    ("2026-11-28T19:00:00Z", "skipped"),
    ("2026-11-27T18:14:59Z", "ALPACA_CLOSE_NOT_READY"),  # shortened Friday
    ("2026-03-06T21:14:59Z", "ALPACA_CLOSE_NOT_READY"),
    ("2026-03-09T20:14:59Z", "ALPACA_CLOSE_NOT_READY"),
    ("2026-03-09T20:15:00Z", "RC1_SHADOW_CONFIGURATION_INVALID"),
])
def test_calendar_precedes_review_and_provider(stamp, status, monkeypatch):
    monkeypatch.setattr(replay, "run", Mock(side_effect=AssertionError))
    report = replay.evening("offline", {}, now=datetime.fromisoformat(stamp))
    assert report.get("reason", report["status"]) == status


def test_only_exact_dated_review_and_isolated_planning_journal(tmp_path, monkeypatch):
    now = datetime.fromisoformat("2026-11-28T01:00:00Z")
    env = dict(STOCKER_RC1_DIRECTORY=str(tmp_path), STOCKER_RC1_SHADOW_ACCOUNT=str(UUID(int=1)))
    review = tmp_path / "reviews" / "2026-11-27.json"
    review.parent.mkdir()
    review.with_name("2026-11-28.json").write_text("{}")
    run = Mock(return_value=dict(status="projected"))
    assert replay.evening("offline", env, now=now)["reason"] == "RC1_DISTRIBUTION_REVIEW_REQUIRED"
    monkeypatch.setattr(replay, "run", run)
    for invalid in (dict(STOCKER_PAPER_DSN="orders"), dict(STOCKER_PAPER_COORDINATOR_DSN="claims"),
                    dict(STOCKER_RC1_DIRECTORY=".")):
        assert replay.evening("offline", env | invalid, now=now)["reason"] == "RC1_SHADOW_CONFIGURATION_INVALID"
    run.assert_not_called()
    assert replay.evening("offline", env, now=now) == dict(status="projected", session="2026-11-27")
    run.assert_called_once_with("offline", datetime.fromisoformat("2026-11-27").date(),
                                str(UUID(int=1)), tmp_path, review, now=now, audit=None)


def test_shadow_service_has_only_the_simulation_entry_point():
    base = Path(__file__).resolve().parents[1] / "deploy/rc1-shadow"
    service = (base / "stocker-rc1-shadow.service").read_text()
    assert [s for s in service.splitlines() if s.startswith("Exec")] == [
        "ExecStart=/usr/bin/env -i PATH=/usr/bin:/bin @RELEASE@/.venv/bin/python -IB "
        "@RELEASE@/rebuild/deploy/shadow_host.py run @SHA@ @STATE@ @PIN@",
        "ExecStartPost=/usr/bin/env -i PATH=/usr/bin:/bin @RELEASE@/.venv/bin/python -IB "
        "@RELEASE@/rebuild/deploy/shadow_host.py publish @SHA@ @STATE@ @PIN@",
        "ExecStopPost=-/usr/bin/env -i PATH=/usr/bin:/bin @RELEASE@/.venv/bin/python -ISB "
        "@RELEASE@/rebuild/deploy/job_usage.py %n ${SERVICE_RESULT}"]
    assert "Requires=stocker-rc1-db.service" in service and "After=stocker-rc1-db.service" in service
    db = (base / "stocker-rc1-db.service").read_text()
    assert "Type=forking" in db and " -w start" in db and "WantedBy=default.target" in db
    assert "KillMode=mixed" in db and "KillSignal=SIGINT" in db
    alert = (base / "stocker-rc1-alert.service").read_text()
    assert "touch -- %h/RC1-ATTENTION" in alert and "logger -p user.err" in alert
    timer = (base / "stocker-rc1-shadow.timer").read_text()
    assert "OnCalendar=Mon..Fri *-*-* 16:16:00 America/New_York" in timer
    assert "Persistent=true" in timer
    for unit in (db, timer, service):
        assert "OnFailure=stocker-rc1-alert.service" in unit
