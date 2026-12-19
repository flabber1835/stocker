"""Local backup capacity checks and the matching Windows readiness probe."""

from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import re
import shutil
import stat
from statistics import median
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
    guest = shutil.disk_usage(folder).free
    if (fs.f_files and fs.f_favail < files + INODES) or guest < minimum:
        raise OSError(errno.ENOSPC, "Insufficient local backup space")
    host = windows_volume(expected)
    backing = shutil.disk_usage(host).free if host else None
    if backing is not None and backing < minimum:
        raise OSError(errno.ENOSPC, "Insufficient backing volume space")
    return guest, backing


def _history(path, today):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return []
    if (info.st_uid != os.getuid() or info.st_mode != stat.S_IFREG | 0o600
            or info.st_nlink != 1 or info.st_size > 4096):
        raise ValueError("Invalid storage history")
    with os.fdopen(os.open(path, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK), "rb") as source:
        if not os.path.samestat(info, os.fstat(source.fileno())):
            raise ValueError("Storage history changed")
        rows = json.loads(source.read(4097))
    if not isinstance(rows, list) or not 1 <= len(rows) <= 30:
        raise ValueError("Invalid history length")
    last = 0
    for row in rows:
        if (not isinstance(row, list) or len(row) != 3 or any(type(x) is not int or not 0 <= x < 2**64 for x in row)
                or not last < row[0] <= today):
            raise ValueError("Invalid history sample")
        last = row[0]
    return [row for row in rows if row[0] > today - 30]


def trend(home, drive, today):
    guest, host = check(home, 0, expected=drive)
    path = home / f".stocker-rc1-space-{drive}.json"
    pending = path.with_suffix(".pending")
    if os.path.lexists(pending):
        raise ValueError("Interrupted storage measurement")
    rows = _history(path, today)
    if not rows or rows[-1][0] < today:
        rows.append([today, guest, host])
        with os.fdopen(os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as output:
            json.dump(rows, output)
            output.flush()
            os.fsync(output.fileno())
        pending.replace(path)
    if len(rows) < 7 or today - rows[0][0] < 7:
        return False
    for column, free in ((1, guest), (2, host)):
        loss = median((a[column] - b[column]) / (b[0] - a[0])
                      for index, a in enumerate(rows) for b in rows[index + 1:])
        if loss > 0 and free - WARNING <= loss * 30:
            return True
    return False


if __name__ == "__main__":
    try:
        drive, = sys.argv[1:]
        if trend(Path.home(), drive, datetime.now(timezone.utc).date().toordinal()):
            sys.exit(2)
    except (ValueError, OSError, RuntimeError):
        sys.exit(1)
