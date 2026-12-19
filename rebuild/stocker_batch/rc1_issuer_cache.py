"""Private RC1 issuer cache. The execution path only calls read()."""

from datetime import datetime, time, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import tempfile
from zoneinfo import ZoneInfo

from . import rc1_issuer_reference as reference
from .planning import PlanningRefused, closing_calendar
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


def _reviews(directory):
    index = directory / "issuer-reviews.json"
    return reference.Reviews(_private_json(index, 128 * 1024)[1]).root if os.path.lexists(index) else ()


def _capacity_risk(now, deadlines):
    if not deadlines:
        return False
    day = now.astimezone(MARKET).date()
    calendar = closing_calendar(day)
    for deadline in sorted(deadlines):
        day = calendar.date_to_session(day + timedelta(days=1), direction="next").date()
        if datetime.combine(day, time(12, 30), MARKET) >= deadline:
            return True
    return False


def queue(directory: Path):
    """Aggregate operational counts. Never fetch, publish or authorize a security."""
    _directory(directory)
    now = reference._now()
    snapshot, _ = _load(directory / NAME, now)
    _require(snapshot.valid_at(now))
    saved = {item.review.cik: item for item in snapshot.filings}
    confirmed = expiring = expired = future = 0
    deadlines = []
    for review in _reviews(directory):
        deadline = review.reviewed + reference.MAX_AGE
        if now >= deadline:
            expired += 1
        elif now < review.reviewed:
            future += 1
        else:
            expiring += deadline <= now + timedelta(days=7)
            item = saved.get(review.cik)
            if item and item.review == review and item.current(now):
                confirmed += 1
            else:
                deadlines.append(deadline)
    return dict(confirmed=confirmed, pending=len(deadlines), expired=expired, expiring=expiring,
                future=future, partial=snapshot.partial, capacity_risk=_capacity_risk(now, deadlines))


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
        current = reference.refresh(email, prior, reviews=_reviews(directory))
        _require(current.observed >= now)
        _publish(path, folder, current, current.observed, initialize=initialize)
        return "partial" if current.partial else "refreshed"
    finally:
        os.close(folder)
