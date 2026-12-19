from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

from deploy import backup_status as status, rc1_files, recovery
from test_rc1_backup import FIRST, REV, meta


def test_retry_only_skips_a_current_clean_generation(tmp_path, monkeypatch):
    state = tmp_path
    backups = state / "backups"
    backups.mkdir(mode=0o700)
    work = backups / "stage"
    work.mkdir(mode=0o700)
    header = meta(work, FIRST)
    receipt = work / "captures/daily" / f"{FIRST}.json"
    receipt.write_bytes(b"daily")
    receipt.chmod(0o600)
    header.captures[f"daily/{FIRST}.json"] = rc1_files.fingerprint(receipt)
    digest = rc1_files.seal(work, header)
    saved = work.rename(backups / f"{FIRST}-{digest}")
    env = dict(STOCKER_RC1_SHADOW_ACCOUNT=header.database.account)
    monkeypatch.setattr(recovery.shadow_host, "inspect", lambda *_: (env, "pin"))
    args = SimpleNamespace(command="backup-due", state=state, revision=REV, pin="pin", scheduled=True)
    clock = datetime.fromisoformat(f"{FIRST}T19:25:00-05:00")
    assert recovery.command(args, clock)["status"] == "pending"
    args.command = "backup"
    backup = Mock(return_value=header.result())
    monkeypatch.setattr(recovery.rc1_backup, "backup", backup)
    assert recovery.command(args, clock)["status"] == "verified"
    args.command = "backup-due"
    assert recovery.command(args, clock)["status"] == "idle"
    backup.assert_called_once()
    assert not status.current(state, REV, str(UUID(int=2)), FIRST)
    assert not status.current(state, "f" * 40, header.database.account, FIRST)
    target = saved / receipt.relative_to(work)
    assert status.current(state, REV, header.database.account, FIRST, bounded=True)
    with monkeypatch.context() as limit:
        fingerprint = Mock(side_effect=AssertionError("oversized receipt"))
        limit.setattr(rc1_files, "fingerprint", fingerprint)
        target.write_bytes(b"x" * 1025)
        assert not status.current(state, REV, header.database.account, FIRST, bounded=True)
        fingerprint.assert_not_called()
    target.write_bytes(b"bad")
    assert recovery.command(args, clock)["status"] == "pending"
    target.write_bytes(b"daily")
    backup.return_value = dict(header.result(), missing_receipts=["earlier"])
    args.command = "backup"
    assert recovery.command(args, clock)["status"] == "attention"
    args.command = "backup-due"
    assert recovery.command(args, clock)["status"] == "pending"
    (state / status.MARKER).chmod(0o644)
    backup.return_value = header.result()
    args.command = "backup"
    result = recovery.command(args, clock)
    assert result["reason"] == "RC1_BACKUP_MARKER_FAILED"
    assert result["backup_verified"] and result["sha256"] == digest
    assert backup.call_count == 3


def test_scratch_warning_keeps_only_a_complete_backup_marker(tmp_path, monkeypatch):
    args = SimpleNamespace(command="backup", state=tmp_path, revision=REV, pin="pin", scheduled=True)
    clock = datetime.fromisoformat(f"{FIRST}T19:25:00-05:00")
    monkeypatch.setattr(recovery.shadow_host, "inspect", lambda *_: ({}, "pin"))
    monkeypatch.setattr(recovery.rc1_scratch, "warning", lambda _: {"old_scratch_entries": 1})
    verified = dict(status="verified", published=str(FIRST), captured=True, sha256="a" * 64)
    backup = Mock(return_value=verified.copy())
    monkeypatch.setattr(recovery.rc1_backup, "backup", backup)
    report = recovery.command(args, clock)
    assert report == verified | dict(status="attention", reason="RC1_SCRATCH_REVIEW",
                                     backup_verified=True, old_scratch_entries=1)
    marker = tmp_path / status.MARKER
    assert marker.read_text() == verified["sha256"]
    backup.return_value = dict(verified, captured=False)
    report = recovery.command(args, clock)
    assert report["reason"] == "RC1_DAILY_INCOMPLETE" and report["old_scratch_entries"] == 1
    assert not marker.read_bytes()


def test_check_only_requests_the_existing_offline_service():
    prefix = Path(__file__).parents[1] / "deploy/rc1-shadow/stocker-rc1-backup-check"
    timer = prefix.with_suffix(".timer").read_text()
    assert timer.count("OnCalendar=") == 2 and "09:50:00" in timer and "19:25:00" in timer
    unit = prefix.with_suffix(".service").read_text()
    assert "recovery.py backup-due" in unit and "RestrictAddressFamilies=AF_UNIX" in unit
    assert [s for s in unit.splitlines() if s.startswith("ExecStart=")] == [
        "ExecStart=/usr/bin/systemctl --user --no-block start stocker-rc1-backup.service"]
