"""Extra RC1 timers are opt-in and use the existing offline replay and backup jobs."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import shlex
import subprocess
import sys
from unittest.mock import MagicMock, Mock

import pytest

from deploy import recovery
from stocker_batch import rc1_daily, rc1_repair
from stocker_batch.planning import PlanningRefused
from test_rc1_restart import recover, sealed as sealed


def test_only_explicit_idle_can_skip_work(tmp_path):
    unit = Path(__file__).parents[1] / "deploy/rc1-shadow/stocker-rc1-repair.service"
    condition, = (s for s in unit.read_text().splitlines() if s.startswith("ExecCondition="))
    assert condition.startswith("ExecCondition=:/usr/bin/env -i ")
    argv = shlex.split(condition.removeprefix("ExecCondition=:"))
    wrapper = argv[:argv.index("@RELEASE@/.venv/bin/python")]
    assert wrapper[-1] == "rc1"
    for result, code in ((0, 0), (42, 1), (1, 255), (2, 255), (255, 255)):
        cmd = [*wrapper, sys.executable, "-IB", "-c", f"raise SystemExit({result})"]
        assert subprocess.run(cmd, capture_output=True, timeout=10).returncode == code
    missing = [*wrapper, str(tmp_path / "missing python")]
    assert subprocess.run(missing, capture_output=True, timeout=10).returncode == 255


@pytest.mark.parametrize("repair,review", [(0, 0), (1, 0), (0, 1), (1, 1)])
def test_late_review_runs_after_partial_repair_without_clearing_failures(tmp_path, repair, review):
    path = Path(__file__).parents[1] / "deploy/rc1-shadow/stocker-rc1-repair.service"
    line, = (s for s in path.read_text().splitlines() if s.startswith("ExecStart="))
    assert line.startswith("ExecStart=:/usr/bin/env -i ")
    argv = shlex.split(line.removeprefix("ExecStart=:"))
    first = argv.index("@RELEASE@/.venv/bin/python")
    assert argv[first:] == ["@RELEASE@/.venv/bin/python", "@RELEASE@/rebuild/deploy/shadow_host.py",
                            "@SHA@", "@STATE@", "@PIN@"]
    host = tmp_path / "stand in.py"
    host.write_text(
        "import sys\n"
        "assert sys.flags.isolated and sys.flags.dont_write_bytecode\n"
        "assert sys.argv[2:] == ['revision', 'private directory', 'pin']\n"
        "print(sys.argv[1])\n"
        f"sys.exit({{'repair': {repair}, 'review': {review}}}[sys.argv[1]])\n")
    result = subprocess.run([*argv[:first], sys.executable, host, "revision", "private directory", "pin"],
                            capture_output=True, text=True, timeout=10)
    assert result.stdout.splitlines() == ["repair", "review"]
    assert result.returncode == (repair or review)


def test_order_and_boundaries_of_extra_wakes():
    units = Path(__file__).parents[1] / "deploy" / "rc1-shadow"
    timer = (units / "stocker-rc1-repair.timer").read_text()
    assert "17..23:40:00 America/New_York" in timer
    assert "12:15:00 America/New_York" in timer and "Persistent=true" in timer
    service = (units / "stocker-rc1-repair.service").read_text()
    assert "recovery.py pending @SHA@ @STATE@ @PIN@" in service
    assert "TimeoutStartSec=25min" in service and "market.env" not in service
    follow = "stocker-rc1-replay.service stocker-rc1-backup.service"
    assert f"Before={follow}" in service
    assert f"OnFailure=stocker-rc1-alert.service {follow}" in service
    assert [s for s in service.splitlines() if s.startswith("ExecStartPost=")] == [
        f"ExecStartPost=/usr/bin/systemctl --user --no-block start {follow}"]
    for job in ("replay", "backup"):
        isolated = (units / f"stocker-rc1-{job}.service").read_text()
        assert "RestrictAddressFamilies=AF_UNIX" in isolated
        assert "market.env" not in isolated and "paper" not in isolated.lower()


@pytest.mark.parametrize("stamp,expected", [
    ("2026-12-09T12:15:00-05:00", True),
    ("2026-12-09T12:30:00-05:00", False),
    ("2026-12-09T17:05:00-05:00", False),
    ("2026-12-09T17:39:59-05:00", False),
    ("2026-12-09T17:40:00-05:00", True),
    ("2026-12-10T04:40:00Z", True),
])
def test_skip_routine_window(monkeypatch, stamp, expected):
    now = datetime.fromisoformat(stamp)
    query = MagicMock()
    monkeypatch.setattr(recovery.psycopg, "connect", query)
    monkeypatch.setattr(recovery.sentinel_checkpoints, "lock_offline", Mock())
    db = query.return_value.__enter__.return_value
    session = recovery.due(now)
    db.execute.return_value.fetchone.return_value = (session - timedelta(days=1), True)
    assert recovery.pending(dict(STOCKER_PLANNING_DSN="dummy",
                                 STOCKER_RC1_SHADOW_ACCOUNT="00000000-0000-0000-0000-000000000001"),
                            session, now) is expected
    assert query.called == expected


def test_healthy_close_skips_work_but_missing_receipt_does_not(sealed):
    r = sealed
    env = dict(STOCKER_PLANNING_DSN=r.dsn, STOCKER_RC1_DIRECTORY=str(r.root),
               STOCKER_RC1_SHADOW_ACCOUNT=str(r.account))
    evening = r.now() + timedelta(hours=1)
    assert recovery.pending(env, r.day, evening)
    assert recover(r, True)["replayed"] == 4
    assert not recovery.pending(env, r.day, evening)
    receipt = rc1_daily.receipt_path(r.root, r.day)
    receipt.write_bytes(b"invalid")
    with pytest.raises(ValueError):
        recovery.pending(env, r.day, evening)
    receipt.unlink()
    assert recovery.pending(env, r.day, evening)


def test_intermediate_timer_checks_pins_and_leaves_full_verification_to_sweeps(sealed, monkeypatch):
    r = sealed
    env = dict(STOCKER_PLANNING_DSN=r.dsn, STOCKER_RC1_DIRECTORY=str(r.root),
               STOCKER_RC1_SHADOW_ACCOUNT=str(r.account))
    assert recover(r, True)["replayed"] == 4
    load = Mock(wraps=rc1_daily._read)
    monkeypatch.setattr(rc1_daily, "_read", load)
    evening = r.now().astimezone(recovery.MARKET_ZONE)
    for hour in range(18, 23):
        assert not recovery.pending(env, r.day, evening.replace(hour=hour, minute=40))
    load.assert_not_called()
    for hour, minute in [(17, 40), (19, 45), (23, 40)]:
        assert not recovery.pending(env, r.day, evening.replace(hour=hour, minute=minute))
        assert load.call_count == len(r.days)
        load.reset_mock()
    wake = evening.replace(hour=20, minute=40)
    path = rc1_daily.receipt_path(r.root, r.days[0])
    original = path.read_bytes()
    receipt = rc1_daily.Receipt.model_validate_json(original)
    path.write_bytes(receipt.model_copy(update={"input_sha256": "0" * 64}).encode())
    with pytest.raises(PlanningRefused):
        recovery.pending(env, r.day, wake)
    path.unlink()
    assert recovery.pending(env, r.day, wake)
    path.write_bytes(original)
    next(r.root.glob("*.gz")).unlink()
    assert not recovery.pending(env, r.day, wake)
    assert recover(r, True)["status"] == "blocked"
    with pytest.raises(PlanningRefused):
        recovery.pending(env, r.day, wake.replace(hour=23))


def test_intermediate_repair_checks_head_and_today_before_replay(sealed, monkeypatch):
    r = sealed
    env = dict(STOCKER_PLANNING_DSN=r.dsn, STOCKER_RC1_DIRECTORY=str(r.root),
               STOCKER_RC1_SHADOW_ACCOUNT=str(r.account))
    monkeypatch.setattr(rc1_repair.rc1_schedule, "_configured", lambda env: True)
    wake = r.now().astimezone(recovery.MARKET_ZONE).replace(hour=19, minute=40)
    load = Mock(wraps=rc1_daily._read)
    monkeypatch.setattr(rc1_daily, "_read", load)
    assert rc1_repair.repair(env, clock=lambda: wake)["status"] == "complete"
    assert [call.args[1] for call in load.call_args_list] == [r.day, r.days[0]]
    rc1_daily.receipt_path(r.root, r.days[2]).write_bytes(b"invalid")
    result = rc1_repair.repair(env, clock=lambda: wake)
    assert result["status"] == "blocked" and result["session"] == str(r.days[2])


@pytest.mark.parametrize("status, code", [("idle", 42), ("pending", 0), ("failure", 255)])
def test_skipped_work_and_failed_validation_are_distinct(status, code, capsys, monkeypatch):
    command = Mock(return_value=dict(status=status))
    if code == 255:
        command.side_effect = OSError("sensitive")
    monkeypatch.setattr(recovery, "command", command)
    assert recovery.main(["pending", "f"*40, "/not-used", "hidden"]) == code
    output = capsys.readouterr()
    assert json.loads(output.err or output.out)["status"] == ("blocked" if code == 255 else status)
    assert "sensitive" not in output.err and "hidden" not in output.err
