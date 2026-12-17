"""Retry local lock contention once per activation, inside the original service timeout."""

from datetime import datetime, timedelta
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from deploy import rc1_database, recovery


NOW = datetime.fromisoformat("2026-12-16T22:05:00Z")


@pytest.mark.parametrize("job", ["backup", "replay"])
def test_timer_has_no_service_restart(job):
    unit = Path(__file__).parents[1] / "deploy" / "rc1-shadow" / f"stocker-rc1-{job}.service"
    lines = unit.read_text().splitlines()
    assert [line for line in lines if line.startswith("Restart=")] == ["Restart=no"]
    assert "TimeoutStartSec=90min" in lines and "OnFailure=stocker-rc1-alert.service" in lines
    command, = [line for line in lines if line.startswith("ExecStart=")]
    assert command.endswith(f"recovery.py {job} @SHA@ @STATE@ @PIN@ --scheduled")


@pytest.mark.parametrize("job", ["backup", "replay"])
@pytest.mark.parametrize("case", ["busy", "ok", "manual", "slow", "attention", "invalid", "reverse", "next"])
def test_bounded_lock_retry(monkeypatch, capsys, job, case):
    busy = (rc1_database.SnapshotBusy("private") if job == "backup"
            else dict(status="blocked", reason="RC1_SHADOW_BUSY"))
    first = {"invalid": ValueError("private"),
             "attention": dict(status="attention", backup_verified=True)}.get(case, busy)
    second = dict(status="verified" if job == "backup" else "ready") if case == "ok" else busy
    execute = Mock(side_effect=[first, second])
    monkeypatch.setattr(recovery, "command", execute)
    wake = NOW + {"reverse": timedelta(seconds=-1), "next": timedelta(days=1)}.get(case, timedelta(minutes=2))
    monkeypatch.setattr(recovery, "datetime", Mock(now=Mock(side_effect=[NOW, wake])))
    monkeypatch.setattr(recovery, "monotonic", Mock(side_effect=[0, 720 if case == "slow" else 1]))
    wait = Mock()
    monkeypatch.setattr(recovery, "sleep", wait)
    argv = [job, "revision", "/state", "pin"]
    if case != "manual":
        argv.append("--scheduled")
    assert recovery.main(argv) == int(case != "ok")
    assert execute.call_count == (2 if case in ("busy", "ok") else 1)
    if case in ("busy", "ok", "reverse", "next"):
        wait.assert_called_once_with(120)
    else:
        wait.assert_not_called()
    output = capsys.readouterr()
    report = json.loads(output.out if case == "ok" else output.err)
    assert "private" not in str(report)
    if case == "attention":
        assert report == first
