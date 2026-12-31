"""One held, read-only Roth session result. Nothing private leaves this process."""
from datetime import UTC, datetime
from decimal import Decimal, ROUND_HALF_EVEN
from email.utils import parsedate_to_datetime
import json
import re
from typing import NamedTuple
from urllib.parse import urlencode

from stocker_batch.planning import closing_calendar

from . import observer
from .observer import _require

_INCOME = frozenset(("CGD", "DIV", "DIVFEE", "DIVNRA", "INT", "INTNRA", "INTTW", "FEE", "PTC", "PTR"))
_CENT = Decimal("0.01")
_LAG = 360_000
_MAX_BODY = 512 << 10
_ISSUES = frozenset(("baseline", "identity", "history", "cashflow", "stale", "transport", "account", "unavailable"))


class _Window(NamedTuple):
    day: str
    prior: str
    prior_close: int
    opening: int
    closing: int
    kind: str


def _window(now: int) -> _Window:
    # XNYS bells occur on the same UTC and local date. Before open roll back
    # one session, including the UTC evening rollover and the full weekend.
    day = datetime.fromtimestamp(now // 1000, UTC).date()
    calendar = closing_calendar(day)
    session = calendar.date_to_session(day, direction="previous")
    if now < int(calendar.session_open(session).timestamp()) * 1000:
        session = calendar.previous_session(session)
    prior = calendar.previous_session(session)
    opening = int(calendar.session_open(session).timestamp())
    closing = int(calendar.session_close(session).timestamp())
    return _Window(str(session.date()), str(prior.date()), int(calendar.session_close(prior).timestamp()),
                   opening, closing, "intraday" if now < closing * 1000 else "close")


def _utc(seconds):
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now():
    return observer.time_ns() // 1_000_000


class _SessionReader(observer._Reader):
    """Extend the 5.6 deadline and TLS context without widening its GET allowlist."""

    def __init__(self, provider, deadline, window, started):
        super().__init__(provider, deadline)
        self.history = "/v2/account/portfolio/history?" + urlencode(dict(
            timeframe="1Min", intraday_reporting="market_hours", pnl_reset="per_day", cashflow_types="ALL",
            start=_utc(window.opening), end=_utc(min(started // 60_000 * 60, window.closing))))
        self.daily = "/v2/account/portfolio/history?" + urlencode(dict(
            timeframe="1D", cashflow_types="ALL", start=_utc(window.prior_close), end=_utc(window.closing)))
        self.activities = "/v2/account/activities?" + urlencode(dict(
            category="non_trade_activity", after=_utc(window.prior_close - 1), page_size=100))

    def read(self, path):
        _require(path in (observer._ACCOUNT, self.history, self.activities, self.daily))
        try:
            return self._get_json(path)
        except observer._Blocked as error:
            if error.args == ("stale",):
                raise
            raise observer._Blocked("transport") from None
        except Exception:
            raise observer._Blocked("transport") from None

    def _get_json(self, path):
        conn = observer.HTTPSConnection("api.alpaca.markets", timeout=min(8, self.remaining()), context=self._tls)
        try:
            conn.request("GET", path, headers={"APCA-API-KEY-ID": self._key, "APCA-API-SECRET-KEY": self._secret})
            response = conn.getresponse()
            _require(response.status == 200)
            stamp = parsedate_to_datetime(response.getheader("Date"))
            size = response.getheader("Content-Length")
            transfer = response.getheader("Transfer-Encoding")
            _require(stamp.tzinfo and abs(_now() - int(stamp.timestamp()) * 1000) <= 30_000, "stale")
            _require(response.getheader("Content-Encoding", "identity").lower() == "identity"
                     and re.fullmatch(r"application/json(?:;\s*charset=utf-8)?",
                                      response.getheader("Content-Type", ""), re.I | re.ASCII)
                     and not any(response.getheader(k) for k in ("Link", "X-Next-Page-Token", "Content-Range"))
                     and (transfer is None or (transfer.lower() == "chunked" and size is None))
                     and (size is None or (re.fullmatch(r"[1-9][0-9]{0,6}", size) and int(size) <= _MAX_BODY)))
            body = response.read(_MAX_BODY + 1)
            _require(0 < len(body) <= _MAX_BODY and (size is None or int(size) == len(body))
                     and self._key.encode() not in body and self._secret.encode() not in body)
        finally:
            conn.close()
        self.remaining()
        return json.loads(body.decode("utf-8"), object_pairs_hook=observer._unique,
                          parse_float=Decimal, parse_constant=observer._invalid_number)


def _amount(value):
    _require(type(value) in (int, Decimal))
    number = Decimal(value)
    _require(number.is_finite() and number.as_tuple().exponent >= -12 and number.copy_abs() < 10**13)
    return number


def _money(value):
    return value.quantize(_CENT, rounding=ROUND_HALF_EVEN)


def _activities(rows):
    # Account activity filters operate on creation time. A settlement date
    # alone cannot show whether a given transfer affected either equity mark.
    _require(type(rows) is list and len(rows) < 100)
    seen = set()
    for row in rows:
        _require(type(row) is dict and row["activity_type"] in _INCOME
                 and type(row["id"]) is str and "::" in row["id"] and row["id"] not in seen)
        seen.add(row["id"])
        observer._decimal(row["net_amount"])


def _marks(row, stamps):
    def series(values):
        _require(type(values) is list and len(values) == len(stamps))
        return [_amount(value) for value in values]

    equity = series(row["equity"])
    change = series(row["profit_loss"])
    series(row["profit_loss_pct"])
    _require(all(mark >= 0 and mark == _money(mark) for mark in equity))
    # The API can omit the optional map when there are no flows. Independently
    # query the non-trade ledger even when a map is returned.
    flows = row.get("cashflow", {})
    _require(type(flows) is dict, "cashflow")
    for code, values in flows.items():
        amounts = series(values)
        _require(code in _INCOME or not any(amounts), "cashflow")
    return equity, change


def _confirm_closes(row, window, started, base, final):
    # A 15:59 label alone could signal a truncated series. Only a second
    # resolution with the matching pair of closes can corroborate that bar.
    closes = [window.prior_close, window.closing]
    midnights = [(t // 86400 + 1) * 86400 for t in closes]
    stamps = row["timestamp"]
    _require(row["timeframe"] == "1D" and stamps in (closes, midnights)
             and all(type(t) is int for t in stamps) and stamps[-1] * 1000 <= started)
    marks, _ = _marks(row, stamps)
    _require(marks[0] == base, "baseline")
    _require(marks[1] == final)


def _result(row, window, started, reader):
    _require(type(row) is dict and row["timeframe"] == "1Min")
    _require(row.get("base_value_asof", window.prior) == window.prior and row.get("base_value") is not None,
             "baseline")
    base = _amount(row["base_value"])
    _require(base > 0 and base == _money(base), "baseline")
    stamps = row["timestamp"]
    _require(type(stamps) is list and 0 < len(stamps) <= 391 and
             all(type(t) is int and t == window.opening + i * 60 for i, t in enumerate(stamps)))
    timestamp = stamps[-1] * 1000
    _require(timestamp <= started, "stale")
    equity, change = _marks(row, stamps)
    delta = equity[-1] - base
    _require(_money(change[-1]) == delta)
    if window.kind == "close":
        _require(stamps[-1] in (window.closing, window.closing - 60), "stale")
        if stamps[-1] != window.closing or "base_value_asof" not in row:
            _confirm_closes(reader.read(reader.daily), window, started, base, equity[-1])
        timestamp = window.closing * 1000
    else:
        _require(started - timestamp < _LAG, "stale")
    return dict(cents=int(delta * 100), date=window.day, kind=window.kind, timestamp=timestamp)


def read_report(provider: dict, expected: str, model: dict) -> dict:
    """A session result or a fixed, non-monetary operator diagnostic."""
    issue = "unavailable"
    try:
        started = _now()
        _require(type(provider) is dict and provider.keys() == {"key", "secret"}
                 and type(provider["key"]) is str and re.fullmatch(r"[A-Za-z0-9]{8,128}", provider["key"])
                 and type(provider["secret"]) is str and re.fullmatch(r"[!-~]{8,256}", provider["secret"])
                 and type(expected) is str and re.fullmatch(r"[A-Za-z0-9]{6,32}", expected)
                 and type(model) is dict and model.keys() == {"deadline"} and type(model["deadline"]) is int)
        _require(started < model["deadline"] <= started + 150_000, "stale")
        window = _window(started)
        reader = _SessionReader(provider, model["deadline"], window, started)
        issue = "account"
        initial = reader.read(observer._ACCOUNT)
        observer._account(initial, expected, {})
        issue = "history"
        history = reader.read(reader.history)
        result = _result(history, window, started, reader)
        issue = "cashflow"
        _activities(reader.read(reader.activities))
        issue = "account"
        final = reader.read(observer._ACCOUNT)
        observer._account(final, expected, {})
        _require(initial["id"] == final["id"], "identity")
        issue = "baseline"
        if window.kind == "intraday":
            for account in (initial, final):
                _require(_money(observer._decimal(account["last_equity"])) == history["base_value"])
        issue = "stale"
        checked = _now()
        _require(started <= checked and _window(checked) == window)
        _require(window.kind == "close" or checked - result["timestamp"] < _LAG)
        reader.remaining()
        return result
    except observer._Blocked as error:
        reason = error.args[0]
        if reason in _ISSUES:
            issue = reason
        elif reason == "subtype":
            issue = "identity"
        elif reason == "obligations":
            issue = "cashflow"
    except Exception:
        # Do not return exception text or any broker or transport detail.
        pass
    return {"issue": issue}


def observe(provider: dict, expected: str, model: dict) -> dict | None:
    report = read_report(provider, expected, model)
    return None if "issue" in report else report
