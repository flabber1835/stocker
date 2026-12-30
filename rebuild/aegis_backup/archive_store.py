"""Owner-private, append-only storage for portable Max frames and dated pins."""

from contextlib import contextmanager
import ctypes
from datetime import date
import errno
import fcntl
from hashlib import file_digest
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from aegis_backup import envelope
from deploy import rc1_files
from stocker_batch.aegis_books import require


ROLE = "aegis-archive.role"


def pin(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value))
    return value


def _publish(pending, target):
    # Linux renameat2(RENAME_NOREPLACE) keeps an interrupted publication from
    # leaving a two-link object that fails the envelope's single-link check.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    at_fdcwd, no_replace = -100, 1
    if rename(at_fdcwd, os.fsencode(pending), at_fdcwd, os.fsencode(target), no_replace):
        error = ctypes.get_errno()
        if error != errno.EEXIST:
            raise OSError(error, os.strerror(error))
    rc1_files.sync(pending.parent)
    rc1_files.sync(target.parent)


def _match(path, data):
    with envelope._read(path, envelope._regular(path, len(data))) as stream:
        require(stream.read(len(data) + 1) == data)


def _record(path, data):
    with TemporaryDirectory(dir=path.parent) as temp:
        pending = Path(temp) / "pending"
        with envelope._create(pending) as out:
            require(out.write(data) == len(data))
            out.flush()
            os.fsync(out.fileno())
        _publish(pending, path)
    _match(path, data)


def outside(path):
    """A private recovery must never be written under another shared archive."""
    require(path.is_absolute() and path.resolve() == path)
    for parent in path.parents:
        require(not os.path.lexists(parent / ROLE))


def role(store, kind, *, initialize=False):
    """A previously used archive can never change its disclosure boundary."""
    require(kind in ("shared", "private"))
    outside(store)
    envelope._private(store)
    marker = store / ROLE
    label = f"aegis-archive/1 {kind}\n".encode("ascii")
    if initialize and not any(store.iterdir()):
        _record(marker, label)
    _match(marker, label)


@contextmanager
def writer(shared, private):
    require(not shared.is_relative_to(private) and not private.is_relative_to(shared))
    envelope._private(shared)
    lock = os.open(shared, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(os.path.samestat(shared.lstat(), os.fstat(lock)))
        role(shared, "shared", initialize=True)
        role(private, "private", initialize=True)
        yield
    finally:
        os.close(lock)


def put(store: Path, folder: Path) -> str:
    """Verify a reused object as strictly as a newly published one."""
    envelope._private(store)
    with TemporaryDirectory(dir=store) as temp:
        pending = Path(temp) / "pending.aegis"
        digest = envelope.seal(folder, pending)
        target = store / f"{pin(digest)}.aegis"
        _publish(pending, target)
    with envelope._read(target, envelope._regular(target, envelope._LIMIT)) as stream:
        require(file_digest(stream, "sha256").hexdigest() == digest)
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


def check_day(store: Path, day: date, digest: str):
    _match(*_day(store, day, digest))
