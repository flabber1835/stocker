"""Shared preflight and order evidence for Alpaca PAPER."""

from datetime import date, datetime, timedelta
from decimal import Decimal
import re
from time import monotonic
from typing import Annotated, Callable, Literal
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import psycopg
from pydantic import AwareDatetime, BaseModel, Field, StrictBool

from . import execution
from .alpaca_paper import FiniteDecimal, PaperAccount, PaperClient, PaperOrder, PaperReadBlocked, client_from_environment
from .execution import ACCOUNT_LOCK
from .planning import closing_calendar, decimal_text

OPENING_WINDOW = timedelta(minutes=15)

CLOSE_BUFFER_SECONDS = 60
MARKET_ZONE = ZoneInfo("America/New_York")
TERMINAL_WITHOUT_FULL_FILL = {"canceled", "expired", "rejected"}
FillDecimal = Annotated[FiniteDecimal, Field(max_digits=28, decimal_places=18)]


def fill_matches_session(filled_at: object, session: str) -> bool:
    if not isinstance(filled_at, str):
        return False
    try:
        timestamp = datetime.fromisoformat(filled_at)
        return timestamp.tzinfo is not None and timestamp.astimezone(MARKET_ZONE).date().isoformat() == session
    except (ValueError, OverflowError):
        return False


class TradingAccount(PaperAccount):
    trading_blocked: StrictBool
    account_blocked: StrictBool


class MarketClock(BaseModel):
    timestamp: AwareDatetime
    is_open: StrictBool
    next_close: AwareDatetime


class Asset(BaseModel):
    symbol: str
    asset_class: Literal["us_equity"] = Field(alias="class")
    status: Literal["active"]
    tradable: StrictBool
    fractionable: StrictBool


class MarketOrder(PaperOrder):
    asset_id: str | None = None
    type: Literal["market"]
    time_in_force: Literal["day"]
    filled_qty: FillDecimal
    filled_avg_price: FillDecimal | None = None

    def matches(self, pending: dict, side: str) -> bool:
        price = self.filled_avg_price
        return (
            self.id.int != 0
            and self.client_order_id == pending["client_order_id"]
            and self.symbol == pending["security_id"]
            and ("asset_id" not in pending or "asset_id" not in self.model_fields_set
                 or self.asset_id == pending["asset_id"])
            and self.side == side
            and self.filled_qty >= 0
            and ("broker_order_id" not in pending or pending["broker_order_id"] == str(self.id))
            and self.filled_qty >= Decimal(pending.get("filled_shares", "0"))
            and (self.filled_qty == 0 or (price is not None and price > 0))
            and (self.status not in {"filled", "partially_filled"} or self.filled_qty > 0)
        )

    def evidence(self, pending: dict) -> dict:
        result = {**pending, "broker_order_id": str(self.id), "broker_status": self.status}
        if self.filled_qty and self.filled_avg_price is not None:
            result["filled_shares"] = decimal_text(self.filled_qty)
            result["fill_price"] = decimal_text(self.filled_avg_price)
        if self.status in TERMINAL_WITHOUT_FULL_FILL:
            result["status"] = "partial" if self.filled_qty else "blocked"
            result["reason"] = f"PAPER_ORDER_{self.status.upper()}"
        return result


def lookup_order(client: PaperClient, order_id: str):
    query = urlencode({"client_order_id": order_id})
    return client.request(f"/v2/orders:by_client_order_id?{query}", allow_missing=True)


def existing_order(client: PaperClient, order_id: str) -> PaperOrder | None:
    raw = lookup_order(client, order_id)
    if raw is None:
        return None
    order = PaperOrder.model_validate(raw)
    if order.id.int == 0 or order.client_order_id != order_id:
        raise PaperReadBlocked("PAPER_ORDER_EVIDENCE_MISMATCH")
    return order


def require_trading_enabled(account: TradingAccount) -> None:
    if account.trading_blocked or account.account_blocked:
        raise PaperReadBlocked("PAPER_ACCOUNT_TRADING_BLOCKED")


def past_deadline(deadline: float) -> bool:
    return monotonic() >= deadline


def check_market_and_asset(client: PaperClient, session: date, symbol: str, asset_id: str | None = None) -> float:
    clock_request_started = monotonic()
    clock = MarketClock.model_validate(client.request("/v2/clock"))
    if not clock.is_open or clock.timestamp.astimezone(MARKET_ZONE).date() != session:
        raise PaperReadBlocked("PAPER_MARKET_NOT_OPEN_FOR_SESSION")
    deadline = clock_request_started + (clock.next_close - clock.timestamp).total_seconds() - CLOSE_BUFFER_SECONDS
    if asset_id is not None:
        calendar = closing_calendar(session)
        if not calendar.is_session(session):
            raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
        opened = calendar.session_open(session).to_pydatetime()
        if not opened <= clock.timestamp < opened + OPENING_WINDOW:
            raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
        remaining = (opened + OPENING_WINDOW - clock.timestamp).total_seconds()
        deadline = min(deadline, clock_request_started + remaining)
    if past_deadline(deadline):
        raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")

    raw = client.request(f"/v2/assets/{symbol}")
    asset = Asset.model_validate(raw)
    if asset_id is not None and raw.get("id") != asset_id:
        raise PaperReadBlocked("PAPER_ASSET_ID_MISMATCH")
    if asset.symbol != symbol:
        raise PaperReadBlocked("PAPER_SYMBOL_MISMATCH")
    if not (asset.tradable and asset.fractionable):
        raise PaperReadBlocked("PAPER_ASSET_NOT_FRACTIONABLE_OR_TRADABLE")
    return deadline


def valid_paper_symbol(symbol: str) -> bool:
    return re.fullmatch(r"[A-Z][A-Z0-9.]{0,14}", symbol) is not None


def run_paper_session(dsn: str, execute: Callable[..., dict], *arguments,
                      simulator_reason: str = "PAPER_JOURNAL_NOT_INITIALIZED", supervised: bool = False) -> dict:
    client = client_from_environment()
    if isinstance(client, dict):
        return client
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute("SELECT pg_advisory_lock(%s, %s)", ACCOUNT_LOCK)
        paper, simulator = connection.execute(f"SELECT {execution.PAPER_INITIALIZED_SQL}, {execution.SIMULATOR_SQL}").fetchone()
        if simulator:
            return dict(status="blocked", reason=simulator_reason)
        if not paper:
            return dict(status="blocked", reason="PAPER_JOURNAL_NOT_INITIALIZED")
        if not supervised and connection.execute(f"""
            SELECT FROM {execution.PLANS} WHERE result->>'status'='rc1_supervised' LIMIT 1
        """).fetchone() is not None:
            return dict(status="blocked", reason="RC1_DEDICATED_JOURNAL")
        return execute(connection, client, *arguments)


def run_paper_order(dsn: str, session: date, symbol: str, execute_order: Callable[..., dict]) -> dict:
    if not valid_paper_symbol(symbol):
        return {"status": "blocked", "reason": "PAPER_SYMBOL_INVALID"}
    return run_paper_session(dsn, execute_order, session, symbol)
