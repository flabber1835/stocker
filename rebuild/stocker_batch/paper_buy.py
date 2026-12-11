"""Submit and reconcile the one-time $100 PAPER buy."""

from datetime import date
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256

from pydantic import ValidationError

from .alpaca_paper import FiniteDecimal, PaperClient, PaperReadBlocked
from .execution import INTENTS, PAPER_ACCOUNT, PREFLIGHT, finish, save_intent
from .paper_orders import (
    MarketOrder, TradingAccount, check_market_and_asset, existing_order, lookup_order,
    past_deadline, require_trading_enabled, run_paper_order,
)
from .planning import decimal_text
from .postgres import TABLE as PLANS
from .postgres import save_result

NOTIONAL = Decimal("100")
FILL_TOLERANCE = Decimal("0.01")


class BuyOrder(MarketOrder):
    notional: FiniteDecimal


def check_new_order(client: PaperClient, account: TradingAccount, session: date, symbol: str) -> float:
    require_trading_enabled(account)
    if account.cash < NOTIONAL:
        raise PaperReadBlocked("INSUFFICIENT_CASH")
    deadline = check_market_and_asset(client, session, symbol)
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
    if not order.matches(pending, "buy") or order.notional != NOTIONAL:
        return {**pending, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}
    if order.filled_qty and price is not None:
        realized = round(Fraction(order.filled_qty) * Fraction(price), 2)
        if (realized > NOTIONAL + FILL_TOLERANCE
                or (order.status == "filled" and realized < NOTIONAL - FILL_TOLERANCE)):
            return {**pending, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}

    result = order.evidence(pending)
    if order.status == "filled":
        result["status"] = "reconciled"
        del result["reason"]
    return finish(connection, result) if result != pending else pending


def buy_once(connection, client: PaperClient, session: date, symbol: str) -> dict:
    day = session.isoformat()
    blocked = {"target_session": day, "status": "blocked"}
    bound = connection.execute(f"SELECT account_id FROM {PAPER_ACCOUNT}").fetchone()
    if bound is not None:
        if bound[0] != client.account_id:
            return {**blocked, "reason": "PAPER_JOURNAL_ACCOUNT_MISMATCH"}
        previous = connection.execute(f"SELECT result FROM {INTENTS} WHERE kind = 'opening' LIMIT 2").fetchall()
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
        previous_order = existing_order(client, order_id)
        if previous_order is not None:
            return {**blocked, "reason": "PAPER_BUY_ALREADY_AT_BROKER", "client_order_id": order_id,
                    "broker_order_id": str(previous_order.id)}
        deadline = check_new_order(client, account, session, symbol)
    except (PaperReadBlocked, ValidationError) as error:
        reason = str(error) if isinstance(error, PaperReadBlocked) else "PAPER_RESPONSE_INVALID"
        return {**blocked, "reason": reason}

    if past_deadline(deadline):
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

    if past_deadline(deadline):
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
    return run_paper_order(dsn, session, symbol, buy_once)
