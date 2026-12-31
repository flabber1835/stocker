"""Held first-opening evidence. Only observe() is a guest result, never an order or funding mandate."""
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from http.client import HTTPException
import re
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from stocker_batch.planning import closing_calendar
from . import observer
from .observer import _require, _Blocked, _decimal
from .session import _utc

_CLOCK = "/v2/clock"
_FRESH = timedelta(seconds=2)
_REASONS = frozenset(("input", "response", "identity", "changed", "restriction", "configuration",
                      "asset", "positions", "orders", "activities", "obligations", "funding",
                      "clock", "window", "quotes", "stale", "transport"))


class _Private(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)

    def __repr_args__(self):
        return ()


class Quote(_Private):
    asset: UUID
    symbol: str
    observed: datetime
    bid: Decimal
    ask: Decimal
    bid_size: int
    ask_size: int


class Position(_Private):
    asset: UUID
    symbol: str
    quantity: Decimal


class Activity(_Private):
    key: str
    kind: str
    net: Decimal | None


class Observations(_Private):
    """Transient measurements only. Never infer settlement, fill matching or account authority."""
    account: UUID
    close: date
    opening: date
    observed: datetime
    received: datetime
    broker: datetime
    is_open: bool
    next_open: datetime
    next_close: datetime
    quotes: tuple[Quote, ...]
    positions: tuple[Position, ...]
    orders: tuple[UUID, ...]
    activities: tuple[Activity, ...]
    cash: Decimal
    power: Decimal
    equity: Decimal
    multiplier: Decimal
    max_multiplier: Decimal
    obligations: tuple[tuple[str, Decimal | None], ...]
    settled: None = None
    approved_cap: None = None
    trading: Literal[False] = False


def _now():
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=observer.time_ns() // 1000)


def _timestamp(text, issue):
    _require(type(text) is str and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})",
        text), issue)
    try:
        return datetime.fromisoformat(text).astimezone(UTC)
    except (ValueError, OverflowError):
        raise _Blocked(issue) from None


class _Schedule:
    def __init__(self, model):
        _require(model.keys() == {"assets", "close", "next", "deadline"}, "input")
        try:
            self.day = date.fromisoformat(model["close"])
            cal = closing_calendar(self.day)
            self.opening = cal.next_session(self.day).date()
            self.prior = cal.session_close(self.day).to_pydatetime()
            self.start = cal.session_open(self.opening).to_pydatetime()
            self.end = cal.session_close(self.opening).to_pydatetime()
            later = cal.next_session(self.opening)
            self.later_open = cal.session_open(later).to_pydatetime()
            self.later_close = cal.session_close(later).to_pydatetime()
        except Exception:
            raise _Blocked("input") from None
        _require(str(self.day) == model["close"] and str(self.opening) == model["next"], "input")
        delay = timedelta(minutes=45)
        _require(_now() >= self.prior + delay and observer.time_ns() // 1_000_000 < model["deadline"]
                 <= int((self.end + delay).timestamp() * 1000), "stale")

    def window(self, at):
        if not self.start <= at < self.end:
            return "closed"
        return "opening" if timedelta(minutes=2) <= at - self.start < timedelta(minutes=15) else "outside"

    def check(self, row, sent):
        _require(type(row) is dict, "clock")
        stamp, opening, closing = (_timestamp(row.get(k), "clock") for k in ("timestamp", "next_open", "next_close"))
        received = _now()
        _require(sent <= received <= sent + _FRESH and abs(received - stamp) <= _FRESH, "clock")
        _require(row.get("is_open") is (self.start <= stamp < self.end)
                 and opening == (self.start if stamp < self.start else self.later_open)
                 and closing == (self.end if stamp < self.end else self.later_close), "clock")
        return dict(broker=stamp, is_open=row["is_open"], next_open=opening, next_close=closing)


class _AccountReader(observer._Reader):
    def activity(self, close):
        query = urlencode(dict(after=_utc(int(close.timestamp()) - 1), page_size=100))
        return self._get_json("/v2/account/activities?" + query, observer._LIMIT)

    def clock(self):
        return self._get_json(_CLOCK, 4096)


class _SipReader(observer._Reader):
    _host = "data.alpaca.markets"

    def get(self, path):
        raise _Blocked("input")

    def quotes(self, names):
        query = urlencode(dict(symbols=",".join(sorted(names)), feed="sip", currency="USD"))
        return self._get_json("/v2/stocks/quotes/latest?" + query, 128 << 10)


def _quotes(data, names):
    _require(type(data) is dict and data.keys() == {"quotes"} and type(data["quotes"]) is dict
             and data["quotes"].keys() == names.keys(), "quotes")
    out = []
    for symbol, uid in names.items():
        item = data["quotes"][symbol]
        _require(type(item) is dict, "quotes")
        bid, ask, bs, size = (item.get(k) for k in ("bp", "ap", "bs", "as"))
        _require(all(type(v) in (Decimal, int) and Decimal(v).is_finite() and Decimal(v).as_tuple().exponent >= -9
                     for v in (bid, ask)) and 0 < bid < ask < 10**11
                 and all(type(v) is int and 0 < v < 10**12 for v in (bs, size)), "quotes")
        out.append(Quote(asset=uid, symbol=symbol, observed=_timestamp(item.get("t"), "quotes"),
                         bid=Decimal(bid), ask=Decimal(ask), bid_size=bs, ask_size=size))
    return tuple(out)


def _activities(rows):
    _require(type(rows) is list and len(rows) < 100, "activities")
    entries = {}
    for row in rows:
        _require(type(row) is dict and type(row.get("id")) is str and "::" in row["id"]
                 and 3 <= len(row["id"]) <= 160 and row["id"] not in entries
                 and type(row.get("activity_type")) is str and re.fullmatch("[A-Z_]{1,32}", row["activity_type"]),
                 "activities")
        amount = row.get("net_amount")
        entries[row["id"]] = Activity(key=row["id"], kind=row["activity_type"],
                                      net=None if amount is None else _decimal(amount))
    return tuple(entries.values())


def _inventory(rows, orders, names):
    positions = []
    for row in rows:
        _require(row.get("side") == "long" and row.get("asset_class") == "us_equity"
                 and type(row.get("symbol")) is str and row["symbol"] in names
                 and row.get("asset_id") == str(names[row["symbol"]]), "positions")
        quantity = _decimal(row.get("qty"))
        _require(0 < quantity < 10**10 and quantity.as_tuple().exponent >= -9, "positions")
        positions.append(Position(asset=names[row["symbol"]], symbol=row["symbol"], quantity=quantity))
    _require(len({p.asset for p in positions}) == len(positions), "positions")
    _require(all(observer._uuid(row.get("id")) for row in orders)
             and len({row["id"] for row in orders}) == len(orders), "orders")
    return tuple(positions), tuple(UUID(row["id"]) for row in orders)


def _inspect(provider, expected, model, report, on_identity):
    assets = observer._inputs(provider, expected, model)
    times = _Schedule(model)
    names = {symbol: UUID(uid) for uid, symbol in assets.items()}
    verified = {"obligations": "unknown", "missing": -1}
    with _AccountReader(provider, model["deadline"]) as reader:
        try:
            initial = observer._snapshot(reader, expected, verified, permit_inventory=True)
        finally:
            report["missing"] = verified["missing"]
        row, config, _, positions, orders = initial
        for uid, symbol in assets.items():
            _require(row["id"] != uid and symbol != expected, "asset")
            asset = reader.get(observer._ASSET + uid)
            _require(type(asset) is dict and asset.get("symbol") == symbol and asset.get("id") == uid
                     and asset.get("class") == "us_equity" and asset.get("status") == "active"
                     and asset.get("tradable") is True and asset.get("fractionable") is True, "asset")
            report["assets"] += 1
        entries = _activities(reader.activity(times.prior))
        report["activities"] = len(entries)
        observed = _now()
        observer._snapshot(reader, expected, verified, initial, permit_inventory=True)
        report.update(verified)
        if on_identity is not None:
            on_identity(UUID(row["id"]))
        holdings, pending = _inventory(positions, orders, names)
        sent = _now()
        clock = times.check(reader.clock(), sent)
        report["clock"] = times.window(clock["broker"])
        with _SipReader(provider, model["deadline"]) as source:
            quotes = _quotes(source.quotes(names), names)
        reader.remaining()
        final = _now()
        _require(observed <= final and abs(final - clock["broker"]) <= _FRESH, "stale")
        _require(times.window(final) == report["clock"], "window")
        _require(all(q.observed <= final for q in quotes), "quotes")
        if report["clock"] == "opening":
            _require(final - observed <= _FRESH and times.window(observed) == "opening", "stale")
            _require(all(times.window(q.observed) == "opening" and final - q.observed <= _FRESH for q in quotes),
                     "quotes")
        report["quotes"] = len(quotes)
    cash, power = _decimal(row["cash"]), _decimal(row["buying_power"])
    evidence = Observations(
        account=UUID(row["id"]), close=times.day, opening=times.opening, observed=observed, received=final, **clock,
        quotes=quotes, positions=holdings, orders=pending, activities=entries, cash=cash, power=power,
        equity=_decimal(row["equity"]), multiplier=_decimal(row["multiplier"]),
        max_multiplier=_decimal(config["max_margin_multiplier"]),
        obligations=tuple((k, _decimal(row[k]) if row.get(k) is not None else None) for k in observer._OBLIGATIONS))
    if abs(cash - power) > 1:
        report["funding"] = "discrepancy"
    elif min(cash, power) < Decimal("0.01"):
        report["funding"] = "empty"
    elif not (holdings or pending or entries) and verified["obligations"] == "clear":
        report["funding"] = "observed"
    report["issue"] = next((name for name, bad in (
        ("positions", holdings), ("orders", pending), ("activities", entries),
        ("obligations", verified["obligations"] != "clear"), ("funding", report["funding"] != "observed"),
        ("window", report["clock"] != "opening")) if bad), "none")
    return evidence


def inspect(provider: dict, expected: str, model: dict, *,
            on_identity: Callable[[UUID], None] | None = None) -> tuple[dict, Observations | None]:
    """Private, transient interface for the held planner. Never serialize the second result."""
    report = dict(version=1, held=True, trading=False, bound=False, identity=False, roth="unknown", assets=0,
                  positions=-1, orders=-1, activities=-1, missing=-1, obligations="unknown", funding="unknown", clock="unknown",
                  quotes=0, issue="response")
    try:
        return report, _inspect(provider, expected, model, report, on_identity)
    except _Blocked as error:
        reason = error.args[0]
        if reason == "obligations":
            report["obligations"] = "present"
        if reason == "subtype":
            reason = "identity"
        report["issue"] = reason if reason in _REASONS else "response"
    except (HTTPException, OSError):
        report["issue"] = "transport"
    except Exception:
        pass  # No exception, input data or broker text crosses the process boundary.
    return report, None


def observe(provider: dict, expected: str, model: dict) -> dict:
    """The only external report. A complete observation still holds all trading."""
    return inspect(provider, expected, model)[0]
