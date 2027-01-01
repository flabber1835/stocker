"""Linux scratch storage for the offline checkpoint drill. No production entry point."""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
from hashlib import sha256
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

from aegis_backup import archive_store, envelope
from stocker_batch.postgres import canonical_json

from . import vault
from .guard_journal import _require


_ROLE = "roth-drill.role"
_LATEST = "latest"
_EMPTY = b"AEGIS-ROTH-EMPTY/1\n"
_PIN_LIMIT = 4096


def _read(path, limit):
    info = envelope._regular(path, limit)
    with envelope._read(path, info) as stream:
        data = stream.read(limit + 1)
    _require(0 < len(data) == info.st_size)
    return data


def _roots(objects, pins):
    _require(not objects.is_relative_to(pins) and not pins.is_relative_to(objects))
    for root in (objects, pins):
        envelope._private(root)
        archive_store.outside(root)
    _require(not objects.samefile(pins))


def initialize(objects: Path, pins: Path) -> None:
    """One explicit setup. Never bootstrap by treating a failed read as an empty store."""
    _roots(objects, pins)
    _require(not any(objects.iterdir()) and not any(pins.iterdir()))
    pair = uuid4().hex.encode("ascii")
    for root in (objects, pins):
        archive_store.role(root, "private", initialize=True)
    archive_store._record(objects / _ROLE, b"objects/" + pair)
    archive_store._record(pins / _LATEST, _EMPTY)
    archive_store._record(pins / _ROLE, b"pins/" + pair)


@dataclass(frozen=True)
class _Folder:
    root: Path
    label: bytes

    def check(self):
        archive_store.role(self.root, "private")
        archive_store._match(self.root / _ROLE, self.label)


class _Objects(_Folder):
    def put_if_absent(self, digest: str, data: bytes) -> None:
        self.check()
        _require(type(data) is bytes and 0 < len(data) <= vault.LIMIT and sha256(data).hexdigest() == digest)
        archive_store._record(self.root / archive_store.pin(digest), data)

    def get(self, digest: str) -> bytes:
        self.check()
        data = _read(self.root / archive_store.pin(digest), vault.LIMIT)
        _require(sha256(data).hexdigest() == digest)
        return data


def _encode(anchor):
    return canonical_json(anchor.model_dump(mode="json"))


class _Pins(_Folder):
    @contextmanager
    def _lock(self, mode):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
            self.check()
            _require(os.path.samestat(self.root.lstat(), os.fstat(fd)))
            yield fd
        finally:
            os.close(fd)

    def _current(self):
        data = _read(self.root / _LATEST, _PIN_LIMIT)
        if data == _EMPTY:
            return None
        anchor = vault.Anchor.model_validate_json(data)
        _require(data == _encode(anchor))
        return anchor

    def latest(self) -> vault.Anchor | None:
        with self._lock(fcntl.LOCK_SH):
            return self._current()

    def compare_and_swap(self, expected: vault.Anchor | None, new: vault.Anchor) -> bool:
        new = vault.Anchor.model_validate(new)
        with self._lock(fcntl.LOCK_EX) as fd:
            current = self._current()
            if current != expected:
                return False
            tip = new.tip
            if current is None:
                _require(tip.sequence == 1 and tip.prior is None)
            else:
                _require(tip.sequence == current.tip.sequence + 1 and tip.prior == current.digest
                         and tip.account == current.tip.account and tip.mandate == current.tip.mandate)
            data = _encode(new)
            _require(len(data) <= _PIN_LIMIT)
            with TemporaryDirectory(dir=self.root) as temp:
                pending = Path(temp) / _LATEST
                with envelope._create(pending) as out:
                    _require(out.write(data) == len(data))
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(pending, self.root / _LATEST)
            os.fsync(fd)
            _require(self._current() == new)
            return True


def connect(objects: Path, pins: Path) -> dict:
    """Supply stores to checkpoint.publish/recover. The caller still needs an independent anchor."""
    _roots(objects, pins)
    label = _read(objects / _ROLE, 40)
    _require(re.fullmatch(rb"objects/[0-9a-f]{32}", label))
    data = _Objects(objects, label)
    latest = _Pins(pins, b"pins/" + label.removeprefix(b"objects/"))
    data.check()
    latest.check()
    return dict(objects=data, pins=latest)
