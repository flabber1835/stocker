"""Exit the position from the one-time Alpaca PAPER buy."""

from datetime import date
from decimal import Decimal
from hashlib import sha256

from pydantic import ValidationError

from .alpaca_paper import PaperClient, PaperReadBlocked
from .execution import INTENTS, PAPER_ACCOUNT, finish, save_intent
from .paper_orders import (
    FillDecimal, MarketOrder, TradingAccount, check_market_and_asset, existing_order,
    lookup_order, past_deadline, require_trading_enabled, run_paper_order,
)
from .planning import decimal_text


class SellOrder(MarketOrder):
    qty: FillDecimal


def position_shares(client: PaperClient, symbol: str) -> Decimal:
    positions = [position for position in client.positions() if position.symbol == symbol]
    if not positions:
        return Decimal(0)
    if len(positions) != 1 or positions[0].side != "long" or positions[0].shares < 0:
        raise PaperReadBlocked("PAPER_POSITION_EVIDENCE_MISMATCH")
    return positions[0].shares


def reconcile(connection, client: PaperClient, pending: dict, raw_order) -> dict:
    if raw_order is None:
        return {**pending, "reason": "PAPER_ORDER_NOT_FOUND"}
    order = SellOrder.model_validate(raw_order)
    shares = Decimal(pending["shares"])
    if (not order.matches(pending, "sell") or order.qty != shares or order.filled_qty > shares
            or (order.status == "filled" and order.filled_qty != shares)):
        return {**pending, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}

    result = order.evidence(pending)
    if order.status == "filled":
        remaining = position_shares(client, pending["security_id"])
        result["remaining_shares"] = decimal_text(remaining)
        if remaining == 0:
            result["status"] = "reconciled"
            del result["reason"]
        else:
            result["reason"] = "PAPER_POSITION_STILL_OPEN"
    return finish(connection, result) if result != pending else pending


def settle(connection, client: PaperClient, pending: dict, *, submit: bool = False) -> dict:
    order_id = pending["client_order_id"]
    try:
        if submit:
            raw = client.request("/v2/orders", order={
                "client_order_id": order_id, "symbol": pending["security_id"], "side": "sell",
                "qty": pending["shares"], "type": "market", "time_in_force": "day",
            })
        else:
            client.account()
            raw = lookup_order(client, order_id)
        return reconcile(connection, client, pending, raw)
    except (PaperReadBlocked, ValidationError) as error:
        reason = str(error) if isinstance(error, PaperReadBlocked) else "PAPER_RESPONSE_INVALID"
        return {**pending, "reason": reason}


def sell_once(connection, client: PaperClient, session: date, symbol: str) -> dict:
    day = session.isoformat()
    blocked = {"target_session": day, "status": "blocked"}
    rows = connection.execute(f"""
        SELECT paper.account_id, opened.result, exited.result
        FROM {PAPER_ACCOUNT} AS paper
        LEFT JOIN {INTENTS} AS opened ON opened.kind = 'opening'
        LEFT JOIN {INTENTS} AS exited ON exited.plan_request_id = opened.plan_request_id AND exited.kind = 'paper_exit'
        LIMIT 2
    """).fetchall()
    if len(rows) != 1:
        return {**blocked, "reason": "PAPER_BUY_JOURNAL_MISSING_OR_AMBIGUOUS"}
    account_id, buy, previous = rows[0]
    if account_id != client.account_id:
        return {**blocked, "reason": "PAPER_JOURNAL_ACCOUNT_MISMATCH"}
    if buy is None or buy["status"] != "reconciled" or "notional" not in buy or buy["security_id"] != symbol:
        return {**blocked, "reason": "PAPER_BUY_NOT_RECONCILED_FOR_SYMBOL"}
    if previous is not None:
        return settle(connection, client, previous) if previous["status"] == "unknown" else previous

    sell_key = f"paper-exit-v1:{buy['client_order_id']}"
    order_id = f"paper-{sha256(sell_key.encode()).hexdigest()[:40]}"
    try:
        account = client.account(TradingAccount)
        require_trading_enabled(account)
        found = existing_order(client, order_id)
        if found is not None:
            return {**blocked, "reason": "PAPER_SELL_ALREADY_AT_BROKER", "client_order_id": order_id,
                    "broker_order_id": str(found.id)}
        deadline = check_market_and_asset(client, session, symbol)
        if client.open_orders():
            return {**blocked, "reason": "PAPER_OPEN_ORDERS_EXIST"}
        shares = position_shares(client, symbol)
        if shares <= 0 or shares != Decimal(buy["filled_shares"]):
            return {**blocked, "reason": "PAPER_POSITION_DIFFERS_FROM_BUY"}
    except (PaperReadBlocked, ValidationError) as error:
        reason = str(error) if isinstance(error, PaperReadBlocked) else "PAPER_RESPONSE_INVALID"
        return {**blocked, "reason": reason}

    if past_deadline(deadline):
        return {**blocked, "reason": "PAPER_MARKET_WINDOW_ELAPSED"}
    # The session lock spans the committed intent and any broker request.
    pending = save_intent(connection, {
        "target_session": day, "plan_request_id": buy["plan_request_id"], "security_id": symbol,
        "client_order_id": order_id, "shares": decimal_text(shares),
    }, shares=shares, notional=None, kind="paper_exit")
    if past_deadline(deadline):
        return finish(connection, {**pending, "status": "blocked", "reason": "PAPER_MARKET_WINDOW_ELAPSED"})
    return settle(connection, client, pending, submit=True)


def run_paper_sell(dsn: str, session: date, symbol: str) -> dict:
    return run_paper_order(dsn, session, symbol, sell_once)
