"""Dated, positive evidence for an RC1 listing. Never extend a ticker from prices alone."""

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import re

from .alpaca_data import MARKET_ZONE
from .alpaca_paper import parse_nonzero_uuid
from .planning import PlanningRefused, session_input
from .rc1_history import screen
from .rc1_universe import Series


VENUES = {"NYSE": "N", "NASDAQ": "Q", "AMEX": "A", "ARCA": "P"}


def invalid():
    return PlanningRefused("RC1_EVIDENCE_INVALID", "Review dated listing evidence")


class ContractConflict(PlanningRefused):
    """Two pages disagree on the coverage of a contract ID."""


def monthly_expiry(calendar, cutoff: date) -> date:
    month = cutoff.replace(day=1)
    while True:
        friday = month + timedelta(days=14 + (4 - month.weekday()) % 7)
        expiry = calendar.date_to_session(friday, direction="previous").date()
        if expiry <= cutoff:
            return expiry
        month = (month - timedelta(days=1)).replace(day=1)


def _positive(value):
    try:
        number = Decimal(str(value))
        return number.is_finite() and number > 0
    except InvalidOperation:
        return False


def contract_ids(rows, expiry, assets, *, previous=None, known=None):
    """Corroborate the stock through the dated underlying and its equity deliverable."""
    admitted, conflict, seen = set(), set(), set()
    if known is None:
        known = {str(a.asset_id): symbol for symbol, a in assets.items()}
    # A malformed sibling must not conceal a duplicate on an earlier page.
    keyed = [(row, parse_nonzero_uuid(row.get("id")) if isinstance(row, dict) else None) for row in rows]
    if previous and any(key in previous for _, key in keyed):
        raise ContractConflict("RC1_EVIDENCE_INVALID", "Duplicate option contract across pages")
    for row, key in keyed:
        if (not key or key in seen or row.get("expiration_date") != str(expiry)
                or row.get("type") != "call" or row.get("status") != "inactive"):
            raise invalid()
        seen.add(key)
        symbol = row.get("root_symbol")
        if isinstance(symbol, (dict, list)) or isinstance(row.get("underlying_asset_id"), (dict, list)):
            raise invalid()
        owner = known.get(row.get("underlying_asset_id"))
        if symbol in assets and (owner != symbol or row.get("underlying_symbol") != symbol):
            conflict.add(symbol)
        if owner and row.get("underlying_symbol") != owner:
            conflict.add(owner)
        if symbol not in assets or owner != symbol or str(row.get("size")) != "100":
            continue
        deliveries = row.get("deliverables")
        if not isinstance(deliveries, list) or len(deliveries) != 1:
            continue
        d = deliveries[0]
        if not isinstance(d, dict):
            raise invalid()
        if (d.get("type") != "equity" or d.get("symbol") != symbol
                or d.get("asset_id") != str(assets[symbol].asset_id) or str(d.get("amount")) != "100"):
            conflict.add(symbol)
            continue
        if row.get("close_price_date") != str(expiry) or not _positive(row.get("close_price")):
            continue
        prefix = symbol + expiry.strftime("%y%m%d") + "C"
        code = row.get("symbol", "")
        if (not isinstance(code, str) or not code.startswith(prefix) or not re.fullmatch("[0-9]{8}", code[len(prefix):])
                or not _positive(row.get("strike_price"))
                or Decimal(str(row["strike_price"])) != Decimal(code[-8:]) / 1000):
            raise invalid()
        admitted.add(symbol)
    if previous is not None:
        previous.update(seen)
    return admitted - conflict, conflict


def valid_cusip(value):
    if not isinstance(value, str) or not re.fullmatch("[A-Z0-9]{8}[0-9]", value):
        return False
    total = 0
    for i, c in enumerate(value):
        n = int(c, 36) * (1 + i % 2)
        total += n // 10 + n % 10
    return total % 10 == 0


def dividend_ids(rows, days, cutoff):
    """Only a unique dated association may be checked against today's asset endpoint."""
    names, identifiers, latest = defaultdict(set), defaultdict(set), {}
    sessions = set(days)
    for row in rows:
        value, symbol = row.get("cusip"), row.get("symbol")
        if not value or not symbol or not row.get("ex_date"):
            continue
        day = session_input(row["ex_date"])
        if days[0] <= day <= days[-1]:
            names[value].add(symbol)
            identifiers[symbol].add(value)
            if day <= cutoff and day in sessions and valid_cusip(value):
                latest[symbol] = max(day, latest.get(symbol, day))
    conflict = {s for s, values in identifiers.items() if len(values) != 1 or any(len(names[v]) != 1 for v in values)}
    return {s: (next(iter(identifiers[s])), d) for s, d in latest.items() if s not in conflict}, conflict


def asset_response(record):
    """Check the original response before selecting fields for identity evidence."""
    return isinstance(record, dict) and "error" not in record and "errors" not in record


def matches(record, asset, cusip):
    return (asset_response(record) and valid_cusip(cusip) and record.get("cusip", cusip) == cusip
            and record.get("id") == str(asset.asset_id) and record.get("exchange") == asset.exchange
            and record.get("symbol") == asset.ticker and record.get("class") == "us_equity"
            and record.get("status") == "active")


def auctions(rows, asset, required):
    """Require an official primary-market close for each literal symbol date."""
    venue = VENUES.get(asset.exchange)
    if not venue:
        return False
    seen = set()
    for row in rows:
        day = session_input(row["d"])
        if day not in required or day in seen:
            raise invalid()
        prints = row.get("c") or []
        if not any(p.get("x") == venue and p.get("c") == "M" and _positive(p.get("p"))
                   and _same_day(p["t"], day) for p in prints):
            return False
        seen.add(day)
    return seen == set(required) and bool(seen)


def _same_day(stamp, day):
    instant = datetime.fromisoformat(stamp)
    return instant.tzinfo is not None and instant.astimezone(MARKET_ZONE).date() == day


def continuous(asset, first, prices, index):
    days = prices.sessions
    bars = prices.equities[asset.ticker].bars
    if first not in days or len(days) != len(bars):
        raise invalid()
    series = screen(Series(asset, first, days[-1], bars), index, days[-1])
    return all(b and b.session == d for d, b in zip(days, series.bars, strict=True) if d >= first)
