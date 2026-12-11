"""Submit and reconcile the one-time $100 PAPER buy."""

from datetime import date
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
import re
from time import monotonic
from typing import Annotated, Literal
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import psycopg
from pydantic import AwareDatetime, BaseModel, Field, StrictBool, ValidationError

from .alpaca_paper import FiniteDecimal, PaperAccount, PaperClient, PaperOrder, PaperReadBlocked, client_from_environment
from .execution import ACCOUNT_LOCK, INTENTS, PAPER_ACCOUNT, PREFLIGHT, finish, save_intent
from .planning import decimal_text
from .postgres import TABLE as PLANS
from .postgres import save_result

NOTIONAL = Decimal("100")
FILL_TOLERANCE = Decimal("0.01")
CLOSE_BUFFER_SECONDS = 60
MARKET_ZONE = ZoneInfo("America/New_York")
TERMINAL_WITHOUT_FULL_FILL = {"canceled", "expired", "rejected"}
FillDecimal = Annotated[FiniteDecimal, Field(max_digits=28, decimal_places=18)]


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


class BuyOrder(PaperOrder):
    type: Literal["market"]
    time_in_force: Literal["day"]
    notional: FiniteDecimal
    filled_qty: FillDecimal
    filled_avg_price: FillDecimal | None = None


def lookup_order(client: PaperClient, order_id: str):
    query = urlencode({"client_order_id": order_id})
    return client.request(f"/v2/orders:by_client_order_id?{query}", allow_missing=True)


def check_new_order(client: PaperClient, account: TradingAccount, session: date, symbol: str) -> float:
    if account.trading_blocked or account.account_blocked:
        raise PaperReadBlocked("PAPER_ACCOUNT_TRADING_BLOCKED")
    if account.cash < NOTIONAL:
        raise PaperReadBlocked("INSUFFICIENT_CASH")
    clock_request_started = monotonic()
    clock = MarketClock.model_validate(client.request("/v2/clock"))
    if not clock.is_open or clock.timestamp.astimezone(MARKET_ZONE).date() != session:
        raise PaperReadBlocked("PAPER_MARKET_NOT_OPEN_FOR_SESSION")
    deadline = clock_request_started + (clock.next_close - clock.timestamp).total_seconds() - CLOSE_BUFFER_SECONDS
    if monotonic() >= deadline:
        raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
    asset = Asset.model_validate(client.request(f"/v2/assets/{symbol}"))
    if asset.symbol != symbol:
        raise PaperReadBlocked("PAPER_SYMBOL_MISMATCH")
    if not (asset.tradable and asset.fractionable):
        raise PaperReadBlocked("PAPER_ASSET_NOT_FRACTIONABLE_OR_TRADABLE")
    if any(position.side == "short" or position.shares < 0 for position in client.positions()):
        raise PaperReadBlocked("PAPER_SHORT_POSITION")
    if client.open_orders():
        raise PaperReadBlocked("PAPER_OPEN_ORDERS_EXIST")
    return deadline


def reconcile(connection, pending: dict, raw_order) -> dict:
    if raw_order is None:
        return {**pending, "reason": "PAPER_ORDER_NOT_FOUND"}
    order = BuyOrder.model_validate(raw_order)
    price = order.filled_avg_price
    if (order.id.int == 0 or order.client_order_id != pending["client_order_id"]
            or order.symbol != pending["security_id"] or order.side != "buy" or order.notional != NOTIONAL
            or order.filled_qty < 0 or (order.filled_qty > 0 and (price is None or price <= 0))
            or (order.status in {"filled", "partially_filled"} and order.filled_qty == 0)):
        return {**pending, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}
    if "broker_order_id" in pending and pending["broker_order_id"] != str(order.id):
        return {**pending, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}
    if order.filled_qty < Decimal(pending.get("filled_shares", "0")):
        return {**pending, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}
    if order.filled_qty and price is not None:
        realized = round(Fraction(order.filled_qty) * Fraction(price), 2)
        if (realized > NOTIONAL + FILL_TOLERANCE
                or (order.status == "filled" and realized < NOTIONAL - FILL_TOLERANCE)):
            return {**pending, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}

    result = {**pending, "broker_order_id": str(order.id), "broker_status": order.status}
    if order.filled_qty and price is not None:
        result["filled_shares"] = decimal_text(order.filled_qty)
        result["fill_price"] = decimal_text(price)
    if order.status == "filled":
        result["status"] = "reconciled"
        del result["reason"]
    elif order.status in TERMINAL_WITHOUT_FULL_FILL:
        result["status"] = "partial" if order.filled_qty else "blocked"
        result["reason"] = f"PAPER_ORDER_{order.status.upper()}"
    return finish(connection, result) if result != pending else pending


def buy_once(connection, client: PaperClient, session: date, symbol: str) -> dict:
    day = session.isoformat()
    blocked = {"target_session": day, "status": "blocked"}
    bound = connection.execute(f"SELECT account_id FROM {PAPER_ACCOUNT}").fetchone()
    if bound is not None:
        if bound[0] != client.account_id:
            return {**blocked, "reason": "PAPER_JOURNAL_ACCOUNT_MISMATCH"}
        previous = connection.execute(f"SELECT result FROM {INTENTS} LIMIT 2").fetchall()
        if len(previous) != 1:
            return {**blocked, "reason": "PAPER_JOURNAL_INTENT_MISSING_OR_AMBIGUOUS"}
        pending = previous[0][0]
        if (pending["target_session"], pending["security_id"]) != (day, symbol):
            return {**blocked, "reason": "PAPER_BUY_ALREADY_JOURNALED"}
        if pending["status"] != "unknown":
            return pending
        try:
            client.account()
            return reconcile(connection, pending, lookup_order(client, pending["client_order_id"]))
        except (PaperReadBlocked, ValidationError) as error:
            reason = str(error) if isinstance(error, PaperReadBlocked) else "PAPER_RESPONSE_INVALID"
            return {**pending, "reason": reason}

    used = connection.execute(f"""
        SELECT EXISTS (SELECT 1 FROM {PLANS})
            OR EXISTS (SELECT 1 FROM {INTENTS}) OR EXISTS (SELECT 1 FROM {PREFLIGHT})
    """).fetchone()[0]
    if used:
        return {**blocked, "reason": "PAPER_JOURNAL_ALREADY_IN_USE"}
    account_key = f"paper-buy-v1:{client.account_id}"
    order_id = f"paper-{sha256(account_key.encode()).hexdigest()[:40]}"
    try:
        account = client.account(TradingAccount)
        already_at_broker = lookup_order(client, order_id)
        if already_at_broker is not None:
            previous_order = PaperOrder.model_validate(already_at_broker)
            if previous_order.id.int == 0 or previous_order.client_order_id != order_id:
                return {**blocked, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}
            return {**blocked, "reason": "PAPER_BUY_ALREADY_AT_BROKER", "client_order_id": order_id,
                    "broker_order_id": str(previous_order.id)}
        deadline = check_new_order(client, account, session, symbol)
    except (PaperReadBlocked, ValidationError) as error:
        reason = str(error) if isinstance(error, PaperReadBlocked) else "PAPER_RESPONSE_INVALID"
        return {**blocked, "reason": reason}

    if monotonic() >= deadline:
        return {**blocked, "reason": "PAPER_MARKET_WINDOW_ELAPSED"}

    plan_id = sha256(f"{account_key}:{day}:{symbol}".encode()).hexdigest()
    plan = {"target_session": day, "exits": {}, "buys": {symbol: decimal_text(NOTIONAL)}}
    with connection.transaction():
        saved = save_result(connection, plan_id, {
            "status": "planned", "request_id": plan_id, "planner_version": "paper-buy-v1", "plan": plan,
        }, target=session, payload={"source": "manual-paper-buy", "symbol": symbol})
        if saved is None:
            return {**blocked, "reason": "PAPER_JOURNAL_ALREADY_IN_USE"}
        connection.execute(f"INSERT INTO {PAPER_ACCOUNT} (account_id) VALUES (%s)", (client.account_id,))
        pending = save_intent(connection, {
            "target_session": day, "plan_request_id": plan_id, "security_id": symbol,
            "client_order_id": order_id, "notional": decimal_text(NOTIONAL),
        }, shares=None, notional=NOTIONAL)

    if monotonic() >= deadline:
        return finish(connection, {**pending, "status": "blocked", "reason": "PAPER_MARKET_WINDOW_ELAPSED"})

    # A lost response must leave a durable UNKNOWN intent for lookup, not resubmission.
    try:
        raw_order = client.request("/v2/orders", order={
            "client_order_id": order_id, "symbol": symbol, "side": "buy", "notional": decimal_text(NOTIONAL),
            "type": "market", "time_in_force": "day",
        })
        return reconcile(connection, pending, raw_order)
    except (PaperReadBlocked, ValidationError) as error:
        reason = str(error) if isinstance(error, PaperReadBlocked) else "PAPER_RESPONSE_INVALID"
        return {**pending, "reason": reason}


def run_paper_buy(dsn: str, session: date, symbol: str) -> dict:
    if re.fullmatch(r"[A-Z][A-Z0-9.]{0,14}", symbol) is None:
        return {"status": "blocked", "reason": "PAPER_SYMBOL_INVALID"}
    client = client_from_environment()
    if isinstance(client, dict):
        return client
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute("SELECT pg_advisory_lock(%s, %s)", ACCOUNT_LOCK)
        return buy_once(connection, client, session, symbol)
