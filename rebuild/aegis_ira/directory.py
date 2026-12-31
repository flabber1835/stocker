"""Verify two reserved raw batches before expanding their simulated stock directories."""
from __future__ import annotations

from datetime import datetime, timedelta
import re
from uuid import UUID

from . import acquisition, guard, inventory, pacing


_MAX_ROWS = 100_000


def _require(ok):
    if not ok:
        raise ValueError("Invalid directory input")


def _select(reply, assets):
    rows = reply.body
    _require(type(rows) is list and 1 <= len(rows) <= _MAX_ROWS)
    _require(type(assets) is tuple and 1 <= len(assets) <= 41)
    expected = {}
    for item in assets:
        _require(isinstance(item, guard.Asset) and type(item.asset) is UUID and item.asset.int
                 and item.asset not in expected and type(item.symbol) is str and guard.valid_paper_symbol(item.symbol))
        expected[item.asset] = item.symbol
    symbols = set(expected.values())
    _require(len(symbols) == len(expected) and guard.BILL in symbols)

    seen, names, selected = set(), set(), {}
    for row in rows:
        _require(type(row) is dict and row["class"] == "us_equity" and row["status"] == "active")
        uid, symbol = inventory._id(row["id"]), row["symbol"]
        _require(row.get("asset_id", row["id"]) == row["id"] and row.get("asset_class", row["class"]) == row["class"])
        _require(type(symbol) is str and re.fullmatch(r"[!-~]{1,64}", symbol)
                 and uid not in seen and symbol.upper() not in names)
        seen.add(uid)
        names.add(symbol.upper())
        if uid in expected or symbol.upper() in symbols:
            _require(expected.get(uid) == symbol and row["tradable"] is True and row["fractionable"] is True)
            selected[uid] = acquisition.Reply("asset", reply.sent, reply.received, row.copy(), uid)
    _require(selected.keys() == expected.keys())
    return tuple(selected[uid] for uid in expected)


def _raw(batch, window, earliest, latest):
    """Check each batch's own page cap and raw mode before replacing either directory."""
    _require(type(batch) is acquisition.Batch and guard._utc(batch.since) and type(batch.replies) is tuple
             and 6 <= len(batch.replies) <= 5 + window.pages)
    required = {"account", "configuration", "positions", "orders", "directory"}
    for reply in batch.replies:
        acquisition._timed(reply)
        _require(batch.since < reply.sent and earliest <= reply.sent <= reply.received <= latest)
        if reply.kind != "activities":
            _require(reply.kind in required)
            required.remove(reply.kind)
        if reply.kind == "directory":
            _require(reply.sent < reply.received)
    _require(not required)
    return max(reply.received for reply in batch.replies)


def _expand(batch, assets):
    replies = []
    for reply in batch.replies:
        if reply.kind == "directory":
            replies.extend(_select(reply, assets))
        else:
            replies.append(reply)
    return acquisition.Batch(batch.since, tuple(replies))


def acquire(first: acquisition.Batch, second: acquisition.Batch, clock: acquisition.Reply, *,
            assets: tuple[guard.Asset, ...], window: pacing.Window, now: datetime, **kwargs) -> inventory.Snapshot:
    """Bind the bulk pair to a reserved interval. Retain original observation age and unknowns."""
    try:
        _require(type(window) is pacing.Window and window.bulk is True and type(assets) is tuple
                 and window.assets == len(assets) and type(window.calls) is int
                 and pacing.read_cost(window.assets, window.pages, bulk=True) <= window.calls <= pacing._LIMIT)
        begin, end = guard.opening_window(kwargs["close"], kwargs["opening"])
        _require(guard._utc(window.start) and guard._utc(window.end) and guard._utc(now)
                 and begin + timedelta(minutes=1) <= window.start < now <= window.end < end)
        acquisition._timed(clock)
        _require(clock.kind == "clock" and window.start <= clock.sent <= clock.received <= now)
        received = _raw(first, window, window.start, clock.sent)
        _raw(second, window, received, clock.sent)
        return acquisition.acquire(_expand(first, assets), _expand(second, assets), clock,
                                   assets=assets, now=now, **kwargs)
    except Exception:
        pass
    raise ValueError("Unverified Roth directory")
