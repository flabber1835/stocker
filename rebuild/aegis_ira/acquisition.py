"""Time a complete pair of simulated inventory batches and the final opening clock."""
from dataclasses import dataclass
from datetime import UTC, date, datetime
import re
from typing import Literal
from uuid import UUID

from stocker_batch.planning import closing_calendar
from . import guard, inventory


@dataclass(frozen=True, repr=False)
class Reply:
    kind: Literal["account", "configuration", "positions", "orders", "asset", "activities", "clock", "directory"]
    sent: datetime
    received: datetime
    body: dict | list[dict] | inventory.Page
    asset: UUID | None = None  # Requested UUID for an asset lookup.


@dataclass(frozen=True, repr=False)
class Batch:
    since: datetime
    replies: tuple[Reply, ...]


def _check(ok):
    if not ok:
        raise ValueError("Invalid acquisition input")


def _timed(reply):
    _check(type(reply) is Reply and type(reply.kind) is str and guard._utc(reply.sent)
           and guard._utc(reply.received) and reply.sent <= reply.received)
    _check(type(reply.asset) is UUID if reply.kind == "asset" else reply.asset is None)


def _read(batch, expected):
    _check(type(batch) is Batch and type(batch.replies) is tuple
           and 1 <= len(batch.replies) - 4 - len(expected) <= 16)
    fields, assets, pages = {}, {}, []
    for reply in batch.replies:
        _timed(reply)
        kind, body = reply.kind, reply.body
        if kind == "asset":
            _check(reply.asset in expected and reply.asset not in assets and type(body) is dict
                   and body["id"] == str(reply.asset))
            assets[reply.asset] = body
        elif kind == "activities":
            _check(type(body) is inventory.Page and type(body.rows) is list and len(body.rows) <= 100
                   and (not pages or pages[-1].received <= reply.sent))
            # A later asset reply cannot make a future posting valid on an earlier page.
            for row in body.rows:
                for key in ("created_at", "transaction_time"):
                    if row.get(key) is not None:
                        _check(inventory._stamp(row[key]) <= reply.received)
            pages.append(reply)
        else:
            _check(kind in ("account", "configuration", "positions", "orders") and kind not in fields)
            fields[kind] = body
    _check(len(fields) == 4 and assets.keys() == expected and 1 <= len(pages) <= 16)
    return inventory.Read(started=min(r.sent for r in batch.replies), received=max(r.received for r in batch.replies),
                          assets=list(assets.values()), since=batch.since, pages=tuple(r.body for r in pages),
                          **fields)


def _stamp(text):
    _check(type(text) is str)
    match = re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.(\d{1,9}))?"
                         r"(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", text, re.ASCII)
    _check(match)
    # datetime truncates sub-microseconds. Preserve them at exact receipt and bell boundaries.
    return datetime.fromisoformat(text).astimezone(UTC), bool((match[1] or "")[6:].strip("0"))


def _clock(clock, close, opening):
    _timed(clock)
    row = clock.body
    _check(clock.kind == "clock" and type(row) is dict and row["is_open"] is True)
    stamp, remainder = _stamp(row["timestamp"])
    _check(clock.sent <= stamp <= clock.received and not (remainder and stamp == clock.received))
    calendar = closing_calendar(close)
    following = calendar.next_session(opening)
    _check(_stamp(row["next_open"]) == (calendar.session_open(following).to_pydatetime(), False)
           and _stamp(row["next_close"]) == (calendar.session_close(opening).to_pydatetime(), False))


def acquire(first: Batch, second: Batch, clock: Reply, *, account: UUID, number: str,
            assets: tuple[guard.Asset, ...], close: date, opening: date, since: datetime, now: datetime,
            prior: inventory.Snapshot | None = None, transfer_planned: bool | None = None) -> inventory.Snapshot:
    """Return private facts with their original age. No spending or settlement inference."""
    try:
        _check(type(close) is date and type(opening) is date and guard._utc(now))
        begin, end = guard.opening_window(close, opening)
        _check(type(assets) is tuple and 1 <= len(assets) <= 41 and any(a.symbol == guard.BILL for a in assets))
        expected = {a.asset for a in assets}
        _check(len(expected) == len(assets))
        left, right = _read(first, expected), _read(second, expected)
        _clock(clock, close, opening)
        _check(begin <= left.started < right.started and right.received <= clock.sent
               and clock.received <= now < end)
        # compare enforces non-overlap, the page cursor, and two seconds from left.started through now.
        return inventory.compare(left, right, account=account, number=number, assets=assets, now=now,
                                 since=since, prior=prior, transfer_planned=transfer_planned)
    except Exception:
        pass
    raise ValueError("Unverified Roth acquisition")
