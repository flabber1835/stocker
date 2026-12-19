"""Read immutable qualification inputs from Alpaca's market-data API."""

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
import json
import os
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from .alpaca_paper import PAPER_BINDINGS, PAPER_ORIGIN, REQUEST_TIMEOUT, RefuseRedirects, parse_nonzero_uuid
from .planning import AlpacaDividend, PlanningRefused
from .json_fields import unique_keys

DATA_ORIGIN = "https://data.alpaca.markets"
MARKET_ZONE = ZoneInfo("America/New_York")
SIP_DELAY = timedelta(minutes=15)
SYMBOLS_PER_REQUEST = 200
MAX_RESPONSE_BYTES = 32 * 1024 * 1024


def action_window(first: date, last: date) -> tuple[date, date]:
    """Processing window for RC1 evidence, separate from event eligibility."""
    return first - timedelta(days=7), last + timedelta(days=90)


def symbol_batches(symbols: set[str]):
    ordered = sorted(symbols)
    for start in range(0, len(ordered), SYMBOLS_PER_REQUEST):
        yield ordered[start:start + SYMBOLS_PER_REQUEST]


def positive_bar_value(bar: dict, field: str, name: str, symbol: str) -> Decimal:
    value = bar.get(field)
    if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
        raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", f"Invalid {name} for {symbol}")
    return value


def daily_bar_time(bar: dict, symbol: str) -> datetime:
    try:
        return datetime.fromisoformat(bar["t"])
    except (KeyError, TypeError, ValueError):
        raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", f"Invalid daily bar timestamp for {symbol}") from None


def is_cash_dividend(announcement: dict, participants: set[str]) -> bool:
    if (str(announcement.get("ca_type")).casefold() != "dividend"
            or str(announcement.get("ca_sub_type")).casefold() not in {"cash", "div"}
            or len(participants) != 1):
        return False
    try:
        cash = Decimal(str(announcement.get("cash")))
        old = Decimal(str(announcement.get("old_rate")))
        new = Decimal(str(announcement.get("new_rate")))
    except InvalidOperation:
        return False
    return cash.is_finite() and cash > 0 and old.is_finite() and new.is_finite() and old == new and old > 0


def confirmed_dividend(symbol: str, day: date, announcement: dict) -> AlpacaDividend:
    cusip = announcement.get("initiating_original_cusip")
    refused = PlanningRefused("PAPER_DIVIDEND_EVIDENCE_INCOMPLETE", f"Verify the current cash dividend for {symbol}")
    if (announcement.get("initiating_symbol") != symbol or announcement.get("target_symbol") != symbol
            or announcement.get("ex_date") != day.isoformat() or announcement.get("target_original_cusip") != cusip
            or announcement.get("currency") not in (None, "USD")
            or Decimal(str(announcement["old_rate"])) != Decimal(1)):
        raise refused
    try:
        event = AlpacaDividend(kind="cash_dividend", security_id=symbol,
                               cash_per_share=str(announcement["cash"]),
                               announcement_id=announcement.get("id"), cusip=cusip,
                               payable_date=announcement.get("payable_date"))
    except ValidationError:
        raise refused from None
    if not event.announcement_id.int or event.payable_date < day:
        raise refused
    return event


def processed_dividend_matches(row: dict, event: AlpacaDividend, ex_date: date) -> bool:
    try:
        rate = Decimal(str(row.get("rate")))
    except InvalidOperation:
        return False
    return (row.get("symbol") == event.security_id and row.get("ex_date") == ex_date.isoformat() and row.get("cusip") == event.cusip
            and row.get("payable_date") == event.payable_date.isoformat()
            and row.get("currency") in (None, "USD") and row.get("foreign") in (None, False)
            and row.get("special") in (None, False) and not row.get("due_bill_on_date") and not row.get("due_bill_off_date")
            and rate.is_finite() and rate == event.cash_per_share)


def _valid_page(payload):
    return (isinstance(payload, dict) and "next_page_token" in payload
            and "error" not in payload and "errors" not in payload)


class MarketData:
    def __init__(self):
        key_id, secret = (os.getenv(name, "").strip() for name in PAPER_BINDINGS[:2])
        if not (key_id and secret):
            raise PlanningRefused("ALPACA_DATA_BINDING_MISSING", "Set the dedicated Alpaca key and secret bindings")
        self._key_id = key_id
        self._secret = secret
        self._opener = build_opener(RefuseRedirects)
        self._bars = {}
        self._checked_actions = {}
        self._cash_dividends = {}
        self._announced_actions = {}

    def _get_json(self, origin: str, path: str, params: dict) -> object:
        request = Request(f"{origin}{path}?{urlencode(params)}", headers={"Accept": "application/json"}, method="GET")
        request.add_unredirected_header("APCA-API-KEY-ID", self._key_id)
        request.add_unredirected_header("APCA-API-SECRET-KEY", self._secret)
        try:
            with self._opener.open(request, timeout=REQUEST_TIMEOUT) as response:
                data = response.read(MAX_RESPONSE_BYTES + 1)
                if len(data) > MAX_RESPONSE_BYTES:
                    raise ValueError("Oversized market response")
                # HTTPResponse.read(size) can return early without raising IncompleteRead.
                if getattr(response, "length", None):
                    raise HTTPException("Incomplete market response")
                return json.loads(data, parse_float=Decimal, parse_int=Decimal, object_pairs_hook=unique_keys)
        except HTTPError as error:
            error.close()
            reason = "ALPACA_DATA_ACCESS_DENIED" if error.code in (401, 403) else "ALPACA_DATA_UNAVAILABLE"
            raise PlanningRefused(reason, f"Alpaca market data returned HTTP {error.code}") from None
        except (OSError, HTTPException):
            raise PlanningRefused("ALPACA_DATA_UNAVAILABLE", "The Alpaca market-data request failed") from None
        except (ValueError, InvalidOperation, RecursionError):
            raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", "Alpaca market data did not contain valid JSON") from None

    def get(self, path: str, params: dict) -> dict:
        payload = self._get_json(DATA_ORIGIN, path, params)
        if not _valid_page(payload):
            raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", "Missing market-data response metadata")
        if payload["next_page_token"] not in (None, ""):
            raise PlanningRefused("ALPACA_DATA_INCOMPLETE", "Additional Alpaca market-data pages are required")
        return payload

    def check_actions(self, symbols: str, prior: date, session: date, *, price_window: bool = False) -> None:
        start, end = (prior + timedelta(days=1)).isoformat(), session.isoformat()
        interval = (start, end)
        checked = self._checked_actions.setdefault(interval, set())
        cash_dividends = self._cash_dividends.setdefault(interval, [])
        requested = set(symbols.split(","))
        unchecked = requested - checked
        for batch in symbol_batches(unchecked):
            payload = self.get("/v1/corporate-actions", {
                "symbols": ",".join(batch), "start": start, "end": end, "data_quality": "all",
            })
            actions = payload.get("corporate_actions")
            if not isinstance(actions, dict) or any(not isinstance(items, list) for items in actions.values()):
                raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", "Missing corporate-action coverage")
            if any(items for kind, items in actions.items() if kind != "cash_dividends"):
                raise PlanningRefused("CORPORATE_ACTIONS_UNSUPPORTED", "The price basis requires a clear action interval")
            for dividend in actions.get("cash_dividends", ()):
                if not isinstance(dividend, dict) or dividend.get("symbol") not in batch:
                    raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", "Cash dividend lacks a requested symbol")
                cash_dividends.append(dividend)
            checked.update(batch)

        if not price_window and any(row["symbol"] in requested for row in cash_dividends):
            raise PlanningRefused("CORPORATE_ACTIONS_UNSUPPORTED", "The shadow book requires a clear action interval")
        for participants, cash_only, _ in self.announcements(interval):
            if not requested.isdisjoint(participants) and not (price_window and cash_only):
                raise PlanningRefused("CORPORATE_ACTIONS_UNSUPPORTED", "The price basis requires a clear ex-date interval")

    def announcements(self, interval: tuple[str, str]) -> list[tuple[set[str], bool, dict]]:
        if interval not in self._announced_actions:
            start, end = interval
            # The market data route can publish by processing date after the ex-date.
            announcements = self._get_json(PAPER_ORIGIN, "/v2/corporate_actions/announcements", {
                "ca_types": "dividend,split,merger,spinoff", "since": start, "until": end, "date_type": "ex_date",
            })
            if not isinstance(announcements, list):
                raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", "Missing ex-date announcement coverage")
            seen = []
            for announcement in announcements:
                if not isinstance(announcement, dict):
                    raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", "Invalid corporate-action announcement")
                names = (announcement.get("initiating_symbol"), announcement.get("target_symbol"))
                if any(symbol is not None and not isinstance(symbol, str) for symbol in names):
                    raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", "Corporate-action announcement has an invalid symbol")
                if not any(name and name.strip() for name in names):
                    identifier = parse_nonzero_uuid(announcement.get("id"))
                    if identifier is None:
                        raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", "Corporate-action announcement lacks usable symbols")
                    raise PlanningRefused("ALPACA_ACTION_IDENTITY_UNRESOLVED",
                                          f"Alpaca announcement {identifier} has no ticker for {start} through {end}")
                participants = {name for name in names if name is not None}
                seen.append((participants, is_cash_dividend(announcement, participants), announcement))
            self._announced_actions[interval] = seen
        return self._announced_actions[interval]

    def paper_dividend_announcements(self, symbols: set[str], prior: date, session: date) -> dict[str, AlpacaDividend]:
        interval = ((prior + timedelta(days=1)).isoformat(), session.isoformat())
        events = {}
        for names, cash_only, announcement in self.announcements(interval):
            if symbols.isdisjoint(names):
                continue
            if not cash_only:
                raise PlanningRefused("CORPORATE_ACTIONS_UNSUPPORTED", "The price basis requires a clear ex-date interval")
            symbol, = names
            event = confirmed_dividend(symbol, session, announcement)
            if symbol in events:
                raise PlanningRefused("PAPER_DIVIDEND_EVIDENCE_INCOMPLETE", f"Ambiguous cash dividend for {symbol}")
            events[symbol] = event
        return events

    def verify_paper_dividends(self, symbols: set[str], prior: date, session: date,
                               events: dict[str, AlpacaDividend], *,
                               retained: Callable[[date], dict[str, AlpacaDividend]] | None = None) -> None:
        self.check_actions(",".join(sorted(symbols)), prior, session, price_window=True)
        interval = ((prior + timedelta(days=1)).isoformat(), session.isoformat())
        if len({event.announcement_id for event in events.values()}) != len(events):
            raise PlanningRefused("PAPER_DIVIDEND_EVIDENCE_INCOMPLETE", "The dividend announcement IDs must be unique")
        processed = set()
        known = {session: events}
        for row in self._cash_dividends[interval]:
            symbol = row["symbol"]
            if symbol not in symbols:
                continue
            refused = PlanningRefused("PAPER_DIVIDEND_EVIDENCE_INCOMPLETE", f"Unmatched processing-date dividend for {symbol}")
            try:
                ex_date = date.fromisoformat(row["ex_date"])
            except (KeyError, TypeError, ValueError):
                raise refused from None
            if ex_date not in known and ex_date < session and retained is not None:
                known[ex_date] = retained(ex_date)
            event = known.get(ex_date, {}).get(symbol)
            key = (symbol, ex_date)
            if event is None or key in processed or not processed_dividend_matches(row, event, ex_date):
                raise refused
            processed.add(key)
    def daily_rows(self, symbols: set[str], session: date, adjustment: str, close_time: datetime) -> dict[str, dict]:
        start = datetime.combine(session, time.min, MARKET_ZONE)
        cached = self._bars.setdefault((session, adjustment, close_time), {})
        for batch in symbol_batches(symbols - cached.keys()):
            payload = self.get("/v2/stocks/bars", {
                "symbols": ",".join(batch), "timeframe": "1Day", "start": start.isoformat(), "end": close_time.isoformat(),
                "feed": "sip", "adjustment": adjustment, "asof": session.isoformat(),
            })
            bars = payload.get("bars")
            if not isinstance(bars, dict) or bars.keys() != set(batch):
                raise PlanningRefused("ALPACA_BARS_INCOMPLETE", f"Missing or unexpected symbols in the {adjustment} SIP bars")
            verified = {}
            for symbol, rows in bars.items():
                if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
                    raise PlanningRefused("ALPACA_BARS_INCOMPLETE", f"Expected one {adjustment} daily SIP bar for {symbol}")
                bar = rows[0]
                if daily_bar_time(bar, symbol) != start:
                    raise PlanningRefused("ALPACA_BAR_SESSION_MISMATCH", f"The {adjustment} SIP bar for {symbol} has the wrong session")
                verified[symbol] = bar
            cached.update(verified)
        return {symbol: cached[symbol] for symbol in sorted(symbols)}

    def _bar_page(self, params, validate):
        return validate(self._get_json(DATA_ORIGIN, "/v2/stocks/bars", params))

    def historical_rows(self, symbols: set[str], sessions: list[date], adjustment: str,
                        close_time: datetime) -> dict[str, dict[date, dict]]:
        expected = {datetime.combine(day, time.min, MARKET_ZONE): day for day in sessions}
        rows = {symbol: {} for symbol in sorted(symbols)}
        for batch in symbol_batches(symbols):
            params = {
                "symbols": ",".join(batch), "timeframe": "1Day",
                "start": datetime.combine(sessions[0], time.min, MARKET_ZONE).isoformat(),
                "end": close_time.isoformat(), "feed": "sip", "adjustment": adjustment,
                "asof": "-", "limit": 10000,
            }
            seen = set()

            def validate(payload):
                if not _valid_page(payload):
                    raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", "Missing historical bar page metadata")
                bars = payload.get("bars")
                if not isinstance(bars, dict) or not set(batch).issuperset(bars):
                    raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", "Unexpected historical SIP bar symbols")
                page = {}
                for symbol, records in bars.items():
                    if not isinstance(records, list) or any(not isinstance(bar, dict) for bar in records):
                        raise PlanningRefused("ALPACA_DATA_INVALID_RESPONSE", "Invalid historical SIP bars")
                    for bar in records:
                        day = expected.get(daily_bar_time(bar, symbol))
                        if day is None or day in rows[symbol] or (symbol, day) in page:
                            raise PlanningRefused("ALPACA_BAR_SESSION_MISMATCH", f"Unexpected or duplicate daily bar for {symbol}")
                        page[symbol, day] = bar
                token = payload["next_page_token"]
                if token is not None and (not isinstance(token, str) or not token.strip() or token in seen or not page):
                    raise PlanningRefused("ALPACA_DATA_INCOMPLETE", "Invalid historical SIP bar continuation")
                return page, token

            while True:
                page, token = self._bar_page(params, validate)
                for (symbol, day), bar in page.items():
                    rows[symbol][day] = bar
                if token is None:
                    break
                seen.add(token)
                params = {**params, "page_token": token}
        return rows

    def session_prices(
        self, symbols: str, session: date, adjustment: str, *, close_time: datetime, opening_symbols: tuple[str, ...] = (),
    ) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
        rows = self.daily_rows(set(symbols.split(",")), session, adjustment, close_time)
        closes = {}
        opening = {}
        for symbol, bar in rows.items():
            closes[symbol] = positive_bar_value(bar, "c", f"{adjustment} SIP close", symbol)
            if symbol in opening_symbols:
                positive_bar_value(bar, "v", f"{adjustment} SIP session volume", symbol)
                opening[symbol] = positive_bar_value(bar, "o", f"{adjustment} SIP open", symbol)
        return closes, opening
