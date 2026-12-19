"""Local registration and supervised review of interrupted database exports."""

from contextlib import ExitStack
import fcntl
from hashlib import sha256
import os
from pathlib import Path
import re
import time

from deploy import rc1_database, rc1_files as files, shadow_host
from deploy.rc1_files import require


TAG = "user.stocker_rc1_work"
EXPORTS = {f"{name}.{table}.bin" for name, tables in rc1_database.TABLES.items() for table in tables}
MAGIC = b"PGCOPY\n\xff\r\n\0"


def _identity(state, work, kind):
    pin = state / "scratch-review"
    shadow_host.private(state, files.DIRECTORY)
    shadow_host.private(work, files.DIRECTORY)
    shadow_host.private(pin, files.REGULAR)
    policy = pin.stat()
    require(policy.st_nlink == 1 and policy.st_size == 10 and pin.read_bytes() == b"review-v1\n")
    owner, target = state.stat(), work.stat()
    return (f"{kind}:{owner.st_dev}:{owner.st_ino}:{policy.st_ino}:{policy.st_ctime_ns}"
            f":{target.st_dev}:{target.st_ino}:{work.name}").encode("ascii")


def register(state, work, kind):
    if os.path.lexists(state / "scratch-review"):
        os.setxattr(work, TAG, _identity(state, work, kind), os.XATTR_CREATE, follow_symlinks=False)
        return True
    return False


def _mount(fd):
    details = Path(f"/proc/self/fdinfo/{fd}").read_text()
    mount, = [line.split()[1] for line in details.splitlines() if line.startswith("mnt_id:")]
    return mount


def review(folder, name, confirmed):
    """Caller holds the backup lock. No recursive removal, no drill cleanup."""
    require(re.fullmatch(r"\.pending-[a-z0-9_]{8}", name))
    work = folder / name
    expected = _identity(folder.parent, work, "backup")
    cutoff = time.time() - 86400
    reviewed = {}
    digest = sha256(expected)
    with ExitStack() as stack:
        def opened(path, directory=True):
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(path, flags | os.O_DIRECTORY if directory else flags)
            stack.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd

        def inspect(path, directory=True):
            shadow_host.private(path, files.DIRECTORY if directory else files.REGULAR)
            fd = opened(path, directory)
            info = os.fstat(fd)
            require(os.path.samestat(info, path.lstat()) and _mount(fd) == mount
                    and max(info.st_mtime, info.st_ctime) <= cutoff)
            if not directory:
                require(info.st_nlink == 1 and os.read(fd, len(MAGIC)) == MAGIC)
            reviewed[path] = info
            digest.update(repr((path.name, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns)).encode())
            return fd

        root = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, root)
        mount = _mount(root)
        stage = inspect(work)
        require(os.getxattr(stage, TAG) == expected and os.listdir(stage) == ["database"])
        database = inspect(work / "database")
        exports = sorted(os.listdir(database))
        require(exports and set(exports) <= EXPORTS)
        for item in exports:
            inspect(work / "database" / item, directory=False)
        token = digest.hexdigest()
        if confirmed is not None:
            require(confirmed == token)
            for path, info in reviewed.items():
                current = path.lstat()
                require(os.path.samestat(info, current) and current.st_ctime_ns == info.st_ctime_ns)
            for item in exports:
                os.unlink(item, dir_fd=database)
            os.rmdir("database", dir_fd=stage)
            os.rmdir(name, dir_fd=root)
            os.fsync(root)
        return dict(status="ready", files=len(exports), sha256=token, removed=confirmed is not None,
                    bytes=sum(reviewed[work / "database" / item].st_size for item in exports))
