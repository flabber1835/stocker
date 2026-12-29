"""Small strict interface between a separate PAPER observer and the public model projection."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import os
import re
import stat
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
TTL = timedelta(minutes=45)


def require(ok):
    if not ok:
        raise ValueError("PAPER display snapshot rejected")


def _day(value):
    result = date.fromisoformat(value)
    require(str(result) == value)
    return result


def _number(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9]{1,30}(?:\.[0-9]{1,30})?", value)
            and Decimal(value) > 0)


def _ticker(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", value))


def validate(data, opening, now):
    require(data.keys() == {"first", "observed", "positions", "fills", "plan"})
    require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", data["observed"]))
    seen = datetime.fromisoformat(data["observed"])
    require(-timedelta(seconds=30) <= now - seen < TTL)
    first = _day(data["first"])
    require(first <= _day(opening))
    previous = seen.astimezone(NY).date()
    positions, fills, plan = data["positions"], data["fills"], data["plan"]
    require(isinstance(positions, list) and len(positions) <= 32 and isinstance(fills, list) and len(fills) <= 60)
    require(previous >= first or not (positions or fills))
    for item in positions:
        require(item.keys() == {"symbol", "shares"})
        _ticker(item["symbol"])
        _number(item["shares"])
    require(len({r["symbol"] for r in positions}) == len(positions))
    for row in fills:
        require(row.keys() == {"day", "symbol", "shares", "side"} and row["side"] in ("BUY", "SELL"))
        _ticker(row["symbol"])
        _number(row["shares"])
        stamp = _day(row["day"])
        require(first <= stamp <= previous)
        previous = stamp
    require(plan.keys() == {"opening", "status", "orders"} and plan["opening"] == opening
            and plan["status"] in ("ready", "pending", "blocked", "past", "unavailable"))
    orders = plan["orders"]
    require(isinstance(orders, list) and len(orders) <= 64 and (plan["status"] == "ready" or not orders))
    for row in orders:
        require(row.keys() == {"symbol", "side", "amount", "unit", "conditional"}
                and type(row["conditional"]) is bool)
        _ticker(row["symbol"])
        buy = row["side"] == "BUY"
        require((buy and row["unit"] == "USD") or
                (row["side"] == "SELL" and row["unit"] == "SHARES" and not row["conditional"]))
        if row["amount"] is not None:
            _number(row["amount"])
        else:
            require(buy and row["conditional"])
    require(len({(o["side"], o["symbol"]) for o in orders}) == len(orders))


def _private(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                and not info.st_mode & 0o077 and 0 < info.st_size <= 65536)
        raw = f.read(65537)
        require(len(raw) == info.st_size)
        return raw


def unique(pairs):
    out = dict(pairs)
    require(len(out) == len(pairs))
    return out


def held(base):
    """A stop is authoritative by presence alone, including a dangling link."""
    return os.path.lexists(base / "paper-state/HOLD") or os.path.lexists(base / "max-incident.json")


def merge(base, view, lineage, now):
    """A missing, stale or unrelated account report never creates a synthetic flat account."""
    try:
        record = json.loads(_private(base / "display/paper.json"), object_pairs_hook=unique)
        require(record.keys() == {"lineage", "mandate", "session", "target", "data"})
        require(record["lineage"] == lineage and record["session"] == view["session"]
                and type(record["target"]) in (int, float) and record["target"] == view["target"])
        require(record["mandate"] == sha256(_private(base / "paper-state/mandate.json")).hexdigest())
        data = record["data"]
        opening = view["nextOpen"]
        validate(data, opening, now)
        if view["attention"] or held(base):
            data["plan"] = dict(opening=opening, status="blocked", orders=[])
        elif now.astimezone(NY).strftime("%Y-%m-%dT%H:%M") >= opening + "T09:30":
            data["plan"] = dict(opening=opening, status="past", orders=[])
        return data
    except (ValueError, OSError, ArithmeticError, TypeError, AttributeError, KeyError, RecursionError, OverflowError):
        return None
