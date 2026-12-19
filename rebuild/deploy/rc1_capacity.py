"""Local backup capacity checks and the matching Windows readiness probe."""

import errno
import os
from pathlib import Path
import re
import shutil
import stat
import sys


RESERVE = 1024**3
WARNING = 10 * RESERVE
INODES = 10_000
PIN = ".stocker-rc1-windows-volume"


def _mounted(drive, lines):
    target = "/mnt/" + drive
    sources = {drive.upper() + ":\\", drive.upper() + ":\\134"}
    for line in lines:
        paths, system = line.split(" - ", 1)
        root, mount = paths.split()[3:5]
        kind, source, options = system.split()[:3]
        if mount == target and root == "/" and source in sources:
            return kind == "drvfs" or kind == "9p" and "aname=drvfs" in options
    return False


def windows_volume(expected=None):
    pin = Path.home() / PIN
    try:
        info = pin.lstat()
    except FileNotFoundError:
        if expected is None:
            return None
        raise
    if (info.st_uid != os.getuid() or info.st_mode != stat.S_IFREG | 0o600
            or info.st_nlink != 1 or info.st_size != 2):
        raise ValueError("Invalid Windows volume pin")
    with os.fdopen(os.open(pin, os.O_NOFOLLOW | os.O_RDONLY), "rb") as source:
        data = source.read(3)
    if not re.fullmatch(rb"[a-z]\n", data):
        raise ValueError("Invalid Windows volume pin")
    drive = data[:1].decode("ascii")
    if expected is not None and drive != expected:
        raise ValueError("Windows volume mismatch")
    with Path("/proc/self/mountinfo").open(encoding="utf-8", errors="replace") as mounts:
        if not _mounted(drive, mounts):
            raise ValueError("Missing Windows volume mount")
    return Path("/mnt") / drive


def check(folder, needed, files=0, *, expected=None):
    minimum = needed + (WARNING if expected is not None else RESERVE)
    fs = os.statvfs(folder)
    if (fs.f_files and fs.f_favail < files + INODES) or shutil.disk_usage(folder).free < minimum:
        raise OSError(errno.ENOSPC, "Insufficient local backup space")
    host = windows_volume(expected)
    if host and shutil.disk_usage(host).free < minimum:
        raise OSError(errno.ENOSPC, "Insufficient backing volume space")


if __name__ == "__main__":
    try:
        drive, = sys.argv[1:]
        check(Path.home(), 0, expected=drive)
    except (ValueError, OSError, RuntimeError):
        sys.exit(1)
