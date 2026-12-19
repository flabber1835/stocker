"""The guest volume alone cannot establish the capacity of its backing disk."""

import errno
from pathlib import Path
from types import SimpleNamespace

import pytest

from deploy import rc1_backup, rc1_capacity as budget


def test_only_approved_windows_mount():
    valid = r"45 26 0:43 / /mnt/d rw - 9p D:\134 rw,aname=drvfs;path=D:\134"
    assert budget._mounted("d", [valid])
    assert budget._mounted("d", [r"1 2 0:3 / /mnt/d rw - drvfs D:\ rw"])
    for change in (("D:", "C:"), ("9p", "ext4"), (" / ", " /nested "), ("drvfs", "other"), ("/mnt/d", "/mnt/c")):
        assert not budget._mounted("d", [valid.replace(*change)])


def test_windows_probe_requires_matching_private_pin(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert budget.windows_volume() is None
    with pytest.raises(FileNotFoundError):
        budget.windows_volume("d")
    pin = tmp_path / budget.PIN
    pin.write_bytes(b"d\n")
    pin.chmod(0o600)
    monkeypatch.setattr(budget, "_mounted", lambda drive, lines: drive == "d")
    assert budget.windows_volume("d") == Path("/mnt/d")
    with pytest.raises(ValueError):
        budget.windows_volume("c")
    pin.chmod(0o644)
    with pytest.raises(ValueError):
        budget.windows_volume()
    pin.chmod(0o600)
    for value in (b"D\n", b"d", b"x\n"):
        pin.write_bytes(value)
        with pytest.raises(ValueError):
            budget.windows_volume()


def test_wsl_drive_mount_when_available():
    mounts = Path("/proc/self/mountinfo").read_text(errors="replace").splitlines()
    if any(" /mnt/c " in line and "aname=drvfs" in line for line in mounts):
        assert budget._mounted("c", mounts)


def test_capacity_rechecked_for_each_write_budget(tmp_path, monkeypatch):
    host = Path("/mnt/d")
    monkeypatch.setattr(budget, "windows_volume", lambda expected: host)
    available = {tmp_path: budget.WARNING, host: budget.WARNING}
    monkeypatch.setattr(budget.shutil, "disk_usage", lambda p: SimpleNamespace(free=available[p]))
    stats = SimpleNamespace(f_files=20000, f_favail=budget.INODES + 6)
    monkeypatch.setattr(budget.os, "statvfs", lambda p: stats)
    budget.check(tmp_path, 0, expected="d")
    available[host] -= 1
    with pytest.raises(OSError):
        budget.check(tmp_path, 0, expected="d")
    available[host] = budget.RESERVE + 50
    rc1_backup._space(tmp_path, 50, 6)
    for need, count in ((51, 6), (50, 7)):
        with pytest.raises(OSError) as failure:
            rc1_backup._space(tmp_path, need, count)
        assert failure.value.errno == errno.ENOSPC
    available[tmp_path] = budget.RESERVE
    with pytest.raises(OSError):
        rc1_backup._space(tmp_path, 1)
