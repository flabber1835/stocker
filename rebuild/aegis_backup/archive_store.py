"""Owner-private, append-only storage for portable Max frames and dated pins."""

from contextlib import contextmanager
import ctypes
from datetime import date
import errno
import fcntl
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from aegis_backup import envelope
from deploy import rc1_files
from stocker_batch.aegis_books import require


ROLE = "aegis-archive.role"
PENDING = tuple(f"{ROLE}.{kind}.pending" for kind in ("shared", "private"))


def pin(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value))
    return value


def _publish(pending, target, *, exclusive=False):
    # Linux renameat2(RENAME_NOREPLACE) keeps an interrupted publication from
    # leaving a two-link object that fails the envelope's single-link check.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    at_fdcwd, no_replace = -100, 1
    if rename(at_fdcwd, os.fsencode(pending), at_fdcwd, os.fsencode(target), no_replace):
        error = ctypes.get_errno()
        if error != errno.EEXIST or exclusive:
            raise OSError(error, os.strerror(error))
    rc1_files.sync(pending.parent)
    rc1_files.sync(target.parent)


def _match(path, data):
    with envelope._read(path, envelope._regular(path, len(data))) as stream:
        require(stream.read(len(data) + 1) == data)


def _record(path, data):
    if os.path.lexists(path):
        _match(path, data)
        rc1_files.sync(path.parent)
        return
    with TemporaryDirectory(dir=path.parent) as temp:
        pending = Path(temp) / "pending"
        with envelope._create(pending) as out:
            require(out.write(data) == len(data))
            out.flush()
            os.fsync(out.fileno())
        _publish(pending, path)
    _match(path, data)


def has_role(path):
    return any(os.path.lexists(path / name) for name in (ROLE, *PENDING))


def outside(path):
    """A private recovery must never be written under another shared archive."""
    require(path.is_absolute() and path.resolve() == path)
    for parent in path.parents:
        require(not has_role(parent))


def _initialize(store, kind, label):
    # Only the reserved, role-specific pending file can survive an interrupted
    # first write. Never infer a role from an arbitrary temporary directory.
    pending = store / f"{ROLE}.{kind}.pending"
    if not any(store.iterdir()):
        with envelope._create(pending):
            pass
    require(set(store.iterdir()) == {pending})
    info = envelope._regular(pending, len(label))
    fd = os.open(pending, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r+b") as stream:
        require(os.path.samestat(info, os.fstat(fd)))
        prefix = stream.read(len(label) + 1)
        require(label.startswith(prefix))
        suffix = label[len(prefix):]
        require(stream.write(suffix) == len(suffix))
        stream.flush()
        os.fsync(fd)
    require(set(store.iterdir()) == {pending})
    _publish(pending, store / ROLE)


def role(store, kind, *, initialize=False):
    """A previously used archive can never change its disclosure boundary."""
    require(kind in ("shared", "private"))
    outside(store)
    envelope._private(store)
    marker = store / ROLE
    label = f"aegis-archive/1 {kind}\n".encode("ascii")
    if initialize and not os.path.lexists(marker):
        _initialize(store, kind, label)
    _match(marker, label)


@contextmanager
def writer(shared, private=None):
    if private is not None:
        require(not shared.is_relative_to(private) and not private.is_relative_to(shared))
    envelope._private(shared)
    lock = os.open(shared, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(os.path.samestat(shared.lstat(), os.fstat(lock)))
        role(shared, "shared", initialize=True)
        if private is not None:
            role(private, "private", initialize=True)
        yield
    finally:
        os.close(lock)


def put(store: Path, folder: Path, *, day: date | None = None) -> str:
    """Verify a reused object as strictly as a newly published one."""
    envelope._private(store)
    require(not store.is_relative_to(folder))
    digest = pin(envelope.frame_digest(folder))
    if day is not None:
        check_day(store, day, digest, missing_ok=True)
    target = store / f"{digest}.aegis"
    if not os.path.lexists(target):
        with TemporaryDirectory(dir=store) as temp:
            pending = Path(temp) / "pending.aegis"
            require(envelope.seal(folder, pending) == digest)
            _publish(pending, target)
    else:
        rc1_files.sync(store)
    require(envelope._snapshot(target, envelope._regular(target, envelope._LIMIT), None) == digest)
    if day is not None:
        pin_day(store, day, digest)
    return digest


def open_into(store: Path, digest: str, folder: Path):
    envelope._private(store)
    envelope.open_into(store / f"{pin(digest)}.aegis", digest, folder)


def size(store: Path, digest: str) -> int:
    envelope._private(store)
    return envelope._regular(store / f"{pin(digest)}.aegis", envelope._LIMIT).st_size


def receipt(private: Path, digest: str, data: bytes):
    role(private, "private")
    _record(private / f"{pin(digest)}.verified.json", data)


def _day(store, day, digest):
    envelope._private(store)
    require(type(day) is date)
    return store / f"{day}.sha256", (pin(digest) + "\n").encode("ascii")


def pin_day(store: Path, day: date, digest: str):
    _record(*_day(store, day, digest))


def check_day(store: Path, day: date, digest: str, *, missing_ok=False):
    path, data = _day(store, day, digest)
    if not missing_ok or os.path.lexists(path):
        _match(path, data)
