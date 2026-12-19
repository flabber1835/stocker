from datetime import datetime
import os
from types import SimpleNamespace
from unittest.mock import Mock

from deploy import rc1_scratch as scratch, recovery, shadow_host


def old(path):
    os.utime(path, (1, 1), follow_symlinks=False)


def test_scratch_counts_only_names_and_never_follows_links(tmp_path):
    state = tmp_path / "state"
    folder = state / "backups"
    folder.mkdir(parents=True)
    earlier = tmp_path / ".rc1-abcdefgh"
    earlier.mkdir()
    old(earlier)
    recent = folder / ".pending-a12b34c5"
    recent.mkdir()
    linked = folder / ".pending-deadbeef"
    linked.symlink_to(earlier)
    unrelated = folder / ".pending-do-not-remove"
    unrelated.write_text("retain")
    old(unrelated)
    retired = folder / (".retired-2026-12-18-" + "a"*64)
    retired.mkdir()
    old(retired)
    assert scratch.warning(state) == {"old_scratch_entries": 2}
    assert earlier.exists() and recent.exists() and linked.is_symlink() and retired.exists()
    assert unrelated.read_text() == "retain"
    folder.rename(state / "preserve")
    assert scratch.warning(state) == {"old_scratch_entries": 1}
    folder.symlink_to(state / "preserve")
    assert scratch.warning(state) == {"scratch_unavailable": True}


def test_warning_keeps_dashboard_and_verified_backup(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "backups"
    folder.mkdir()
    pending = folder / ".pending-12345678"
    pending.mkdir()
    old(pending)
    now = datetime.fromisoformat("2026-12-18T22:05:00Z")
    publish = Mock(return_value=True)
    monkeypatch.setattr(shadow_host, "publish_dashboard", publish)
    assert shadow_host.refresh(tmp_path, {}, "watch", now=now) == 1
    publish.assert_called_once()
    warning = capsys.readouterr().err
    assert "RC1_SCRATCH_REVIEW" in warning and pending.name not in warning
    monkeypatch.setattr(shadow_host, "inspect", Mock(return_value=({}, "pin")))
    args = SimpleNamespace(command="backup", state=tmp_path, revision="test", pin="pin")
    saved = dict(status="verified", captured=True, published="2026-12-18", sha256="a"*64)
    monkeypatch.setattr(recovery.rc1_backup, "backup", Mock(return_value=saved.copy()))
    report = recovery.command(args, now)
    assert report == saved | dict(status="attention", backup_verified=True, reason="RC1_SCRATCH_REVIEW",
                                  old_scratch_entries=1)
    assert pending.exists()
