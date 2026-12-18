"""Private RC1 issuer cache. The execution path only calls read()."""

from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import tempfile
from zoneinfo import ZoneInfo

from . import rc1_issuer_reference as reference
from .planning import PlanningRefused
from .postgres import canonical_json, unique_keys

NAME = "issuer-reference.json"
MAX_BYTES = 10 * 1024 * 1024
MARKET = ZoneInfo("America/New_York")


def _require(condition):
    if not condition:
        raise ValueError("Invalid private issuer evidence")


def _directory(directory):
    info = directory.lstat()
    _require(directory.resolve(strict=True) == directory and info.st_uid == os.getuid()
             and info.st_mode == stat.S_IFDIR | 0o700)


def _encode(snapshot, attempted):
    state = dict(snapshot=snapshot.model_dump(mode="json"), digest=snapshot.digest, attempted=attempted.isoformat())
    return canonical_json(dict(state=state, sha256=sha256(canonical_json(state)).hexdigest()))


def _private_json(path, limit):
    with os.fdopen(os.open(path, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        _require(info.st_uid == os.getuid() and info.st_mode == stat.S_IFREG | 0o600
                 and info.st_nlink == 1 and 0 < info.st_size <= limit)
        raw = stream.read(limit + 1)
        _require(len(raw) == info.st_size and os.path.samestat(path.lstat(), info))
    return raw, json.loads(raw, object_pairs_hook=unique_keys)


def _load(path, now):
    raw, data = _private_json(path, MAX_BYTES)
    state = data["state"]
    snapshot = reference.restore(state["snapshot"], state["digest"])
    attempted = datetime.fromisoformat(state["attempted"])
    _require(attempted.utcoffset() == timedelta(0) and snapshot.observed <= attempted <= now
             and _encode(snapshot, attempted) == raw)
    return snapshot, attempted


def read(directory: Path) -> reference.Snapshot:
    """Verify the last complete observation. No writes, provider access or retry."""
    try:
        _directory(directory)
        now = reference._now()
        snapshot, _ = _load(directory / NAME, now)
        if snapshot.valid_at(now):
            return snapshot
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        pass
    raise PlanningRefused("RC1_ISSUER_REFERENCE_INVALID", "Check private issuer evidence and its expiry")


def _publish(path, folder, snapshot, attempted, *, initialize=False):
    raw = _encode(snapshot, attempted)
    _require(len(raw) <= MAX_BYTES)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            os.fchmod(out.fileno(), 0o600)
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
            if initialize:
                os.link(temp, path, follow_symlinks=False)
            else:
                os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    os.fsync(folder)


def maintain(directory: Path, email: str, *, initialize=False) -> str:
    """Bootstrap explicitly. A scheduled refresh cannot start over after a lost or damaged file."""
    import fcntl

    _directory(directory)
    path = directory / NAME
    folder = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _require(os.path.samestat(directory.lstat(), os.fstat(folder)))
        now = reference._now()
        local = now.astimezone(MARKET)
        _require(local.hour != 9)
        prior = None
        if initialize:
            _require(not os.path.lexists(path))
        else:
            prior, attempted = _load(path, now)
            if not prior.partial and prior.observed.astimezone(MARKET).date() == local.date():
                return "current"
            if now - attempted < timedelta(hours=1):
                return "partial" if prior.partial else "deferred"
            _publish(path, folder, prior, now)
        index = directory / "issuer-reviews.json"
        reviews = reference.Reviews(_private_json(index, 128 * 1024)[1]).root if os.path.lexists(index) else ()
        current = reference.refresh(email, prior, reviews=reviews)
        _require(current.observed >= now)
        _publish(path, folder, current, current.observed, initialize=initialize)
        return "partial" if current.partial else "refreshed"
    finally:
        os.close(folder)
