"""Private, GET-only projection of the bound PAPER account for Aegis Max."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import re
from uuid import UUID
from zoneinfo import ZoneInfo


_MARKET = ZoneInfo("America/New_York")
# One bounded rolling page, newest first. Query even before the first open.
FILL_PATH = "/v2/account/activities/FILL?direction=desc&page_size=60"


def _check(valid):
    if not valid:
        raise ValueError("Invalid PAPER observation")


def _timestamp(value):
    _check(isinstance(value, str) and re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|[+-]\d\d:\d\d)", value, re.ASCII))
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _positive(value):
    _check(isinstance(value, str) and re.fullmatch(r"[0-9]{1,30}(?:\.[0-9]{1,30})?", value)
           and Decimal(value) > 0)
    return value


def _symbol(row, paper):
    _check(isinstance(row, dict) and row.get("asset_class", "us_equity") == "us_equity")
    if "account_id" in row:
        _check(UUID(row["account_id"]) == paper)
    symbol = row["symbol"]
    _check(isinstance(symbol, str) and re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol))
    return symbol


def _positions(rows, paper):
    _check(isinstance(rows, list) and len(rows) <= 32)
    positions, assets, symbols = [], set(), set()
    for row in rows:
        symbol = _symbol(row, paper)
        asset = UUID(row["asset_id"])
        _check(asset.int and asset not in assets and symbol not in symbols and row["side"] == "long")
        assets.add(asset)
        symbols.add(symbol)
        positions.append(dict(symbol=symbol, shares=_positive(row["qty"])))
    return sorted(positions, key=lambda p: p["symbol"])


def _fills(rows, mandate, now, today):
    _check(isinstance(rows, list) and len(rows) <= 60)
    fills, seen = [], set()
    for row in rows:
        _check(isinstance(row, dict) and row["activity_type"] == "FILL")
        activity = row["id"]
        _check(isinstance(activity, str) and activity.strip() and activity not in seen)
        seen.add(activity)
        stamp = _timestamp(row["transaction_time"])
        _check(stamp <= now)
        day = stamp.astimezone(_MARKET).date()
        if day < mandate.first:
            # Ignore old account history, but do not certify a flat start
            # when the broker reports trading today before the mandate.
            _check(day < today)
            continue
        _check(row["type"] in ("fill", "partial_fill") and UUID(row["order_id"]).int)
        _check(row["side"] in ("buy", "sell"))
        _positive(row["price"])
        # Multiple executions can share one order. Each has its own qty.
        fills.append((stamp, dict(day=day.isoformat(), symbol=_symbol(row, mandate.paper),
                                  side=row["side"].upper(), shares=_positive(row["qty"]))))
    return [item for _, item in sorted(fills, key=lambda pair: pair[0], reverse=True)]


def account(client, mandate, now):
    """Return only verified holdings and executions. Failure is never an empty book."""
    try:
        _check(isinstance(mandate.paper, UUID) and mandate.paper.int and client.account_id == mandate.paper)
        _check(type(mandate.first) is date and isinstance(now, datetime) and now.utcoffset() is not None)
        now = now.astimezone(timezone.utc)
        today = now.astimezone(_MARKET).date()
        bound = client.request("/v2/account")
        _check(UUID(bound["id"]) == mandate.paper and bound["status"] == "ACTIVE" and bound["currency"] == "USD")
        clock = _timestamp(client.request("/v2/clock")["timestamp"])
        _check(abs(clock - now) <= timedelta(minutes=2) and clock.astimezone(_MARKET).date() == today)
        positions = _positions(client.request("/v2/positions"), mandate.paper)
        fills = _fills(client.request(FILL_PATH), mandate, now, today)
        _check(today >= mandate.first or not positions)
        return dict(positions=positions, fills=fills)
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, ArithmeticError):
        raise ValueError("Invalid PAPER observation") from None
