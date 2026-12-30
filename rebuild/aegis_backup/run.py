"""Linux half of the private Windows backup command. Always run with python -IB."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import resource
import secrets
import shutil
import sys
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aegis_backup import capture, envelope, recovery
from deploy import aegis_daily as daily, aegis_cold_switch as switch
from stocker_batch.aegis_books import require


KEY = daily.BASE.parent / ".aegis-max-backup/recovery.key"
STAGE = Path("/mnt/c/Users/mbron/AppData/Local/AegisMaxBackup/stage")


def initialize(key):
    # Creating the directory is itself the once-only marker. Fail closed
    # even if an interrupted setup left the directory empty.
    require(key.parent.parent.resolve(strict=True) == key.parent.parent)
    key.parent.mkdir(mode=0o700)
    switch.private(key.parent)
    fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write((secrets.token_hex(32) + "\n").encode("ascii"))
        out.flush()
        os.fsync(out.fileno())
    switch._sync(key.parent)
    switch._sync(key.parent.parent)
    return dict(status="created")


@contextmanager
def _exclusive(key):
    switch.private(key.parent)
    fd = os.open(key.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(os.path.samestat(key.parent.lstat(), os.fstat(fd)))
        require(envelope._regular(key, 65).st_size == 65)
        yield
    finally:
        os.close(fd)


def _reserve(size):
    # The VHDX and Windows stage may consume the same physical free space.
    needed = (10 << 30) + 6 * size
    require(all(shutil.disk_usage(p).free >= needed for p in ("/var/tmp", "/mnt/c", daily.BASE.parent)))


def _archive(name):
    path = Path(name)
    require(path.parent == STAGE and re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,145}\.gpg", path.name)
            and path.resolve() == path)
    return path


def _seal(archive):
    require(not os.path.lexists(archive))
    _reserve(1 << 30)
    with TemporaryDirectory(prefix="mx-", dir="/var/tmp") as scratch:
        source = Path(scratch) / "backup"
        meta = capture.collect(source)
        _reserve(sum(p.stat().st_size for p in source.rglob("*") if p.is_file()))
        digest = envelope.seal(source, archive, KEY)
    return dict(status="sealed", sha256=digest, close=meta["close"], lineage=meta["lineage"],
                held=any(meta["stops"].values()))


def execute(args):
    if args == ["init-key"]:
        return initialize(KEY)
    with _exclusive(KEY):
        if len(args) == 2 and args[0] == "seal":
            return _seal(_archive(args[1]))
        if len(args) == 4 and args[0] == "extract":
            archive = _archive(args[1])
            _reserve(archive.stat().st_size)
            return recovery.extract(archive, args[2], KEY, args[3])
        require(len(args) == 3 and args[0] in ("drill", "compare"))
        archive = _archive(args[1])
        _reserve(archive.stat().st_size)
        return recovery.drill(archive, args[2], KEY, compare=args[0] == "compare")


def main(args):
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        require(sys.flags.isolated and sys.flags.dont_write_bytecode
                and Path(sys.executable) == daily.RUNTIME and os.getuid() == os.geteuid() == 1002
                and Path.home() == daily.BASE.parent
                and not any(k.startswith(("PG", "APCA_", "ALPACA_", "STOCKER_")) for k in os.environ))
        result = execute(args)
    except Exception:
        # Never pass native exceptions, connection settings or records to Windows.
        print('{"status":"failed"}')
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
