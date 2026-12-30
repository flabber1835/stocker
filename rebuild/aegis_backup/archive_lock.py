"""Serialize expensive archive commands with the local backup job."""

from contextlib import contextmanager
import os
from pathlib import Path
import stat


@contextmanager
def exclusive():
    home = Path.home()
    if home.resolve(strict=True) != home:
        raise ValueError("Use a direct home directory")
    if os.name == "nt":
        import msvcrt

        installed = home / "AppData/Local/AegisMaxBackup"
        path = installed / "operation.lock" if installed.is_dir() else home / ".aegis-max-backup.lock"
        if path.resolve() != path:
            raise ValueError("Invalid lock path")
        with path.open("a+b") as lock:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            yield
        return

    import fcntl

    # Same directory lock as run._exclusive on the installed Linux host.
    directory = home / ".aegis-max-backup"
    directory.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = os.fstat(fd)
        if (info.st_uid != os.getuid() or info.st_mode != stat.S_IFDIR | 0o700
                or not os.path.samestat(directory.lstat(), info)):
            raise ValueError("Invalid lock directory")
        yield
    finally:
        os.close(fd)
