"""Read-only, same-session market supplement for isolated research books."""

from __future__ import annotations

from base64 import b64decode, b64encode
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from http.client import HTTPException, HTTPSConnection
import json
from math import isfinite
from pathlib import Path
import re
import stat
from typing import TYPE_CHECKING
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from deploy import aegis_supplement as extra, shadow_host
from stocker_batch import aegis_exchange as exchange, aegis_market, rc1_actions, rc1_event_parser
from stocker_batch.json_fields import unique_keys
from stocker_batch.planning import closing_calendar, session_input

if TYPE_CHECKING:
    from stocker_batch import testudo_evidence

_NY = ZoneInfo("America/New_York")
_DATA = "data.alpaca.markets"
_UST = "home.treasury.gov"
_LIMIT = 256 * 1024


class SourceUnavailable(ValueError):
    """No usable response yet. A received supplement still needs full validation."""


def _roles():
    from stocker_batch import rc1_evidence
    from stocker_batch.v3_allocation import BILL

    raw = Path(aegis_market.__file__).with_name("aegis_instruments.json").read_bytes()
    roles = json.loads(raw, object_pairs_hook=unique_keys)
    benchmark = roles["benchmark"]["symbol"]
    codes = {v["symbol"]: v["cusip"] for v in roles.values()}
    if (set(roles) != {"benchmark", "defensive"} or len(codes) != 2 or roles["defensive"]["symbol"] != BILL
            or not re.fullmatch("[A-Z]{1,5}", benchmark) or len(set(codes.values())) != 2
            or not all(rc1_evidence.valid_cusip(code) for code in codes.values())):
        raise ValueError("Invalid Aegis instrument roles")
    return benchmark, BILL, codes


BENCHMARK, SLEEVE, _CUSIPS = _roles()


def _require(valid):
    if not valid:
        raise ValueError("Incomplete or conflicting Aegis Max market context")


def _clock():
    return datetime.now(timezone.utc)


def _scope(day, observation, stamp):
    calendar = closing_calendar(day)
    receipt = observation.receipt
    _require(calendar.is_session(day) and receipt.session == day and receipt.version == "rc1-daily-1"
             and receipt.captured_at.utcoffset() is not None and stamp.utcoffset() is not None
             and receipt.captured_at.astimezone(_NY).date() == stamp.astimezone(_NY).date() == day)
    close = calendar.session_close(day).to_pydatetime()
    _require(close + timedelta(minutes=15) <= receipt.captured_at <= stamp
             and stamp >= close + timedelta(minutes=45))
    prior = calendar.previous_session(day).date()
    lag = calendar.previous_session(prior).date()
    return prior, lag, close


def _targets(prior, lag, close):
    start = datetime.combine(prior, time.min, _NY)
    bars = dict(symbols=",".join((SLEEVE, BENCHMARK)), timeframe="1Day", start=start.isoformat(),
                end=close.isoformat(), feed="sip", asof="-", limit=10000)
    for adjustment in ("raw", "all"):
        yield _DATA, "/v2/stocks/bars?" + urlencode(dict(bars, adjustment=adjustment))
    for year in (lag.year - 1, lag.year):
        yield _UST, (f"/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{year}/all"
                     f"?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv")


def _headers(state_dir):
    shadow_host.private(state_dir, stat.S_IFDIR | 0o700)
    path = state_dir / "market.env"
    info = path.lstat()
    _require(info.st_nlink == 1 and 0 < info.st_size <= 8192)
    values = shadow_host.settings(path)
    _require(values.keys() == shadow_host.BINDINGS)
    result = {"APCA-API-KEY-ID": values["STOCKER_ALPACA_PAPER_KEY_ID"],
              "APCA-API-SECRET-KEY": values["STOCKER_ALPACA_PAPER_SECRET_KEY"]}
    _require(all(v and v.isascii() and v.isprintable() and not any(c.isspace() for c in v)
                 for v in result.values()))
    return result


def _get(host, path, headers):
    _require((host == _DATA and path.startswith("/v2/stocks/bars?"))
             or (host == extra.PAPER and re.fullmatch(r"/v2/assets/[A-Z0-9]{8}[0-9]", path))
             or (host == exchange.HOST and not headers and (
                 path == exchange.FEED or re.fullmatch(r"/TraderNews\.aspx\?id=ECA[0-9]{4}-[0-9]{1,5}", path)))
             or (host == _UST and not headers and path.startswith("/resource-center/data-chart-center/")))
    connection = HTTPSConnection(host, timeout=12)
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        _require(response.status == 200 and response.getheader("Content-Encoding", "identity") == "identity")
        raw = response.read(_LIMIT + 1)
        _require(raw and len(raw) <= _LIMIT and not response.length)
        return raw
    except (HTTPException, OSError, ValueError):
        raise SourceUnavailable("Aegis Max market source unavailable") from None
    finally:
        connection.close()


def acquire(state_dir: Path, day: date, observation: testudo_evidence.Record, *, tracked=None, screen=None) -> bytes:
    """Only the installed worker calls this. The caller pins and persists the bytes."""
    scope = _scope(day, observation, _clock())
    headers = _headers(state_dir)
    bodies = {}

    def fetch(host, path):
        raw = _get(host, path, headers if host in (_DATA, extra.PAPER) else {})
        _require(all(value.encode() not in raw for value in headers.values()))
        return b64encode(raw).decode("ascii")

    for host, path in _targets(*scope):
        bodies[f"https://{host}{path}"] = fetch(host, path)
    envelope = dict(schema="aegis-context/1", session=str(day), captured_at=_clock().isoformat(),
                    observation=observation.digest, receipt=observation.receipt_sha256, sources=bodies)
    if tracked is not None:
        additional = extra.acquire(state_dir, observation, scope[0], scope[2], _clock(), fetch, tracked)
        envelope.update(schema="aegis-context/5", equity=additional, captured_at=_clock().isoformat())
    payload = json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode()
    decoded = decode(payload, day, observation)
    if screen is not None:
        screen(payload, decoded)
    return payload


def _positive(n):
    _require(isinstance(n, Decimal) and n.is_finite() and 0 < float(n) < float("inf"))
    return n


def _bars(raw, prior, day):
    feed = json.loads(raw, object_pairs_hook=unique_keys, parse_float=Decimal, parse_int=Decimal)
    _require(set(feed) == {"bars", "next_page_token"} and feed["next_page_token"] in (None, "")
             and feed["bars"].keys() == _CUSIPS.keys())
    marks = {}
    for symbol, rows in feed["bars"].items():
        _require(isinstance(rows, list) and len(rows) == 2)
        for session, row in zip((prior, day), rows):
            _require(datetime.fromisoformat(row["t"]) == datetime.combine(session, time.min, _NY))
            _positive(row["v"])
            marks[symbol, session] = (_positive(row["o"]), _positive(row["c"]))
    return marks


def _terms(actions, prior, day):
    groups = actions.groups
    _require(actions.start == day - timedelta(days=7) and actions.end == day + timedelta(days=90)
             and any(groups.values()))
    names, codes = set(_CUSIPS), set(_CUSIPS.values())
    rc1_actions.check_interval(groups, prior, day, names, codes)
    seen, cash, ratio = set(), {}, Decimal(1)
    for kind, rows in groups.items():
        for row in rows:
            if not rc1_actions.overlaps(kind, row, names, codes):
                continue
            when = row.get("ex_date") or row.get("effective_date")
            _require(when)
            if session_input(when) != day:
                continue
            symbol = row.get("symbol")
            _require(symbol in names and symbol not in seen and row.get("ex_date") == str(day)
                     and not row.get("stock_movements") and not rc1_actions.extra_split_party(row))
            seen.add(symbol)
            code = _CUSIPS[symbol]
            _require(all(row.get(k, code) == code for k in ("old_cusip", "new_cusip", "cusip"))
                     and row.get("new_symbol", symbol) == symbol)
            if kind == "cash_dividends":
                rc1_event_parser._payment(row, day)
                _require(row.get("cusip") == code and not row["foreign"] and not row["special"])
                cash[symbol] = _positive(row["rate"])
            else:
                reverse = kind == "reverse_splits"
                _require(symbol == SLEEVE and (reverse or kind == "forward_splits")
                         and row.get("old_cusip" if reverse else "cusip") == code)
                ratio = _positive(row["new_rate"]) / _positive(row["old_rate"])
                _require(ratio != 1 and (ratio < 1) == reverse)
    return cash, ratio


def _market(day, obs, prior, raw, adjusted):
    cash, ratio = _terms(obs.actions, prior, day)
    quote = obs.prices.equities[SLEEVE]
    bar, = quote.bars
    _require(bar and bar.session == day and bar.volume > 0 and isfinite(bar.volume)
             and (quote.raw_open, bar.raw_close) == raw[SLEEVE, day])
    for session in (prior, day):
        _require(float(adjusted[BENCHMARK, session][1]) == obs.prices.spy[session])
    for symbol in _CUSIPS:
        _require(raw[symbol, day] == adjusted[symbol, day])
        old = raw[symbol, prior][1]
        comparable = adjusted[symbol, prior][1]
        units = ratio if symbol == SLEEVE else Decimal(1)
        if symbol in cash or units != 1:
            expected = (old - cash.get(symbol, 0)) / units
            _require(comparable != old and abs(comparable - expected) <= Decimal("0.005"))
        else:
            _require(raw[symbol, prior] == adjusted[symbol, prior])
    return aegis_market.Observation(session=day, spy_close=float(raw[BENCHMARK, day][1]),
                                    prior_spy_close=float(raw[BENCHMARK, prior][1]),
                                    prior_bil_close=float(raw[SLEEVE, prior][1]),
                                    spy_cash=float(cash.get(BENCHMARK, 0)), bil_open=float(quote.raw_open),
                                    bil_close=float(bar.raw_close), bil_cash=float(cash.get(SLEEVE, 0)),
                                    bil_ratio=float(ratio))


def decode(payload: bytes, day: date, observation: testudo_evidence.Record) -> tuple:
    """Rebuild from independently pinned bytes and a verified Testudo observation."""
    try:
        _require(0 < len(payload) <= 64 * _LIMIT)
        envelope = json.loads(payload, object_pairs_hook=unique_keys)
        extended = envelope["schema"] in ("aegis-context/2", "aegis-context/3", "aegis-context/4", "aegis-context/5")
        keys = {"schema", "session", "captured_at", "observation", "receipt", "sources"}
        if extended:
            keys.add("equity")
        _require(set(envelope) == keys and (extended or envelope["schema"] == "aegis-context/1")
                 and envelope["session"] == str(day)
                 and envelope["observation"] == observation.digest
                 and envelope["receipt"] == observation.receipt_sha256)
        stamp = datetime.fromisoformat(envelope["captured_at"])
        _require(stamp <= _clock())
        prior, lag, close = _scope(day, observation, stamp)
        urls = [f"https://{host}{path}" for host, path in _targets(prior, lag, close)]
        sources = envelope["sources"]
        _require(sources.keys() == set(urls))
        bodies = [b64decode(sources[url], validate=True) for url in urls]
        _require(all(0 < len(body) <= _LIMIT for body in bodies))
        raw, adjusted, *annual = bodies
        rates = {}
        for year, data in zip((lag.year - 1, lag.year), annual, strict=True):
            entries = aegis_market.treasury_csv(data)
            _require(entries and all(d.year == year and d <= day for d in entries))
            rates.update((d, bp) for d, bp in entries.items() if d <= lag)
        aegis_market.asof(lag, rates)
        aegis_market.asof(closing_calendar(day).session_offset(day, -128).date(), rates)
        market = _market(day, observation, prior, _bars(raw, prior, day), _bars(adjusted, prior, day))
        if extended:
            return market, rates, extra.verify(envelope["equity"], observation, prior, close, stamp,
                                               components=envelope["schema"] != "aegis-context/2",
                                               legacy=envelope["schema"] in ("aegis-context/2", "aegis-context/3"),
                                               legacy_model=envelope["schema"] != "aegis-context/5")
        return market, rates
    except (ArithmeticError, AttributeError, KeyError, RecursionError, TypeError, ValueError):
        raise ValueError("Aegis Max market supplement failed verification") from None
