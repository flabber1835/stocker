"""Submit and reconcile dollar-denominated PAPER buys."""

from contextlib import nullcontext
from datetime import date
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
import re

from pydantic import ValidationError

from . import disputes
from .alpaca_paper import FiniteDecimal, PaperClient, PaperReadBlocked, parse_nonzero_uuid
from .execution import INTENTS, ORDER_PENDING, PAPER_ACCOUNT, PREFLIGHT, finish, outstanding_order_id, save_intent
from .paper_coordination import SubmissionClaims
from .paper_orders import (
    GuardedClient, MarketOrder, TradingAccount, check_market_and_asset, existing_order,
    check_position_identity, confirm_acknowledged, order_account, fill_matches_session, intent_block, lookup_order,
    max_opening, past_deadline, prepare_submission, require_trading_enabled, run_paper_order, submit_order,
)
from .planning import decimal_text
from .postgres import TABLE as PLANS
from .postgres import save_result
from .purchase_cost import FILL_TOLERANCE, buy_cost_matches, filled_buy_matches, full_buy_cost_matches, realized_buy_cost

NOTIONAL = Decimal("100")


class BuyOrder(MarketOrder):
    notional: FiniteDecimal

    def partial_below_principal(self):
        return (self.filled_avg_price is not None
                and Fraction(self.filled_qty) * Fraction(self.filled_avg_price) < Fraction(self.notional))


def check_new_order(client: PaperClient, account: TradingAccount, session: date, symbol: str, notional: Decimal,
                    *, new_position: bool = False, starting: str | None = None,
                    asset_id: str | None = None, proposal: dict | None = None,
                    expected_positions: dict[str, tuple[str, Decimal]] | None = None) -> float:
    require_trading_enabled(account)
    if account.cash < notional:
        raise PaperReadBlocked("INSUFFICIENT_CASH")
    if proposal is not None and (not parse_nonzero_uuid(asset_id)
                                 or proposal["account"]["assets"].get(symbol) != asset_id):
        raise PaperReadBlocked("PAPER_ASSET_ID_MISMATCH")
    if expected_positions is None:
        deadline = check_market_and_asset(client, session, symbol, asset_id)
    else:
        deadline = check_market_and_asset(client, session, symbol, asset_id, formation=True)
    positions = client.positions()
    if any(position.side == "short" or position.shares < 0 for position in positions):
        raise PaperReadBlocked("PAPER_SHORT_POSITION")
    if expected_positions is not None:
        actual = {p.symbol: (str(p.asset_id), p.shares) for p in positions}
        if len(actual) != len(positions) or actual != expected_positions:
            raise PaperReadBlocked("RC1_POSITION_DISCREPANCY")
    if starting is not None:
        existing = [p.shares for p in positions if p.symbol == symbol]
        if len(existing) > 1 or (existing[0] if existing else Decimal(0)) != Decimal(starting):
            raise PaperReadBlocked("PAPER_STARTING_BALANCE_MISMATCH")
    check_position_identity(positions, symbol, asset_id)
    if new_position and any(position.symbol == symbol and position.shares > 0 for position in positions):
        raise PaperReadBlocked("PAPER_ADMISSION_POSITION_EXISTS")
    if client.open_orders():
        raise PaperReadBlocked("PAPER_OPEN_ORDERS_EXIST")
    if proposal is not None:
        from .rc1_admission import check_positions

        check_positions(proposal, symbol, positions)
    return deadline


def reconcile(connection, pending: dict, raw_order, *, fractional_client=None, formation=False, posting=None) -> dict:
    if "max_completion" in pending:
        from . import aegis_evidence
        if not formation or fractional_client is None or not aegis_evidence.valid_intent(pending):
            return {**pending, "reason": "PAPER_FILL_SESSION_MISMATCH"}
    if raw_order is None:
        return {**pending, "reason": "PAPER_ORDER_NOT_FOUND"}
    order = BuyOrder.model_validate(raw_order)
    notional = Decimal(pending["notional"])
    price = order.filled_avg_price
    approved = "plan_approval_id" in pending
    if (not order.matches(pending, "buy", max_wire=raw_order if formation else None) or order.notional != notional
            or formation and order.status == "partially_filled" and not order.partial_below_principal()):
        return {**pending, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}
    if formation:
        from . import aegis_evidence

        if not aegis_evidence.unique_ack(connection, pending, order.id):
            return {**pending, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}
        if order.status == "filled" and not aegis_evidence.times(
                pending["target_session"], order.filled_at, intent=pending.get("intent_at"), wire=raw_order,
                record=pending):
            return {**pending, "reason": "PAPER_FILL_SESSION_MISMATCH"}
    fractional = fractional_client is not None and approved and "approved_notional" in pending
    realized = None
    if order.filled_qty and price is not None:
        realized = realized_buy_cost(order.filled_qty, price)
        if not buy_cost_matches(notional, realized, order.status, funded="approved_notional" in pending,
                                approved=approved, fractional=fractional):
            return {**pending, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}

    result = order.evidence(pending)
    if fractional and formation and (order.status == "filled" or result.get("status") == "partial"):
        # Retain explicit wire precision. Never infer it from a normalized price.
        wire = raw_order.get("filled_avg_price")
        if isinstance(wire, str) and re.fullmatch(r"[0-9]+\.[0-9]{6}", wire):
            result["average_wire"] = wire
    if order.status == "filled":
        if approved:
            if not fill_matches_session(order.filled_at, pending["target_session"]):
                return {**pending, "reason": "PAPER_FILL_SESSION_MISMATCH"}
            result["filled_at"] = order.filled_at
        result["status"] = "reconciled"
        del result["reason"]
        if fractional and realized != notional:
            from . import rc1_posted

            if posting is not None:
                # Pin this acknowledgement even if the account lags or the proof rolls back.
                saved = finish(connection, dict(result, status="unknown", reason="RECONCILIATION_REQUIRED"))
                try:
                    posting(realized)
                except PaperReadBlocked as error:
                    return dict(saved, reason=str(error))
            with connection.transaction():
                connection.execute("SET LOCAL synchronous_commit = on")
                saved = finish(connection, result)
                rc1_posted.verify_debit(connection, fractional_client, saved)
                return saved
    return finish(connection, result) if result != pending else pending


def settle(connection, client: PaperClient, pending: dict, *, deadline: float | None = None, claim=None,
           fractional=False, formation=False, posting=None) -> dict:
    order_id = pending["client_order_id"]
    try:
        if deadline is not None:
            raw_order, refused = submit_order(client, deadline, {
                "client_order_id": order_id, "symbol": pending["security_id"], "side": "buy",
                "notional": pending["notional"], "type": "market", "time_in_force": "day",
            }, claim=claim)
            if refused is not None:
                return refused
        else:
            client.account()
            raw_order = lookup_order(client, order_id)
        result = reconcile(connection, pending, raw_order, fractional_client=client if fractional else None,
                           formation=formation, posting=posting)
    except (PaperReadBlocked, ValidationError) as error:
        reason = str(error) if isinstance(error, PaperReadBlocked) else "PAPER_RESPONSE_INVALID"
        return {**pending, "reason": reason}
    if deadline is None:
        return result
    return confirm_acknowledged(client, deadline, result, lambda saved, raw: reconcile(
        connection, saved, raw, fractional_client=client if fractional else None, formation=formation, posting=posting))


def execute_planned_buy(connection, client: PaperClient, session: date, intent: dict, claims: SubmissionClaims,
                        *, bind_account: bool, submission_deadline: float | None, cash_limit: Decimal | None = None,
                        expected_cash: Decimal | None = None, required_cash: Decimal | None = None,
                        prior_equity: Decimal | None = None, proposal: dict | None = None,
                        new_position: bool = False, fractional: bool = False,
                        expected_positions: dict[str, tuple[str, Decimal]] | None = None) -> dict:
    plan_id, order_id, symbol = (intent[key] for key in ("plan_request_id", "client_order_id", "security_id"))
    notional = Decimal(intent["notional"])
    blocked = {**intent, "status": "blocked"}
    stored = connection.execute(f"""
        SELECT client_order_id, security_id, notional, result FROM {INTENTS}
        WHERE plan_request_id = %s AND kind = 'paper_entry' AND security_id = %s
    """, (plan_id, symbol)).fetchone()
    if stored is not None:
        pending = stored[3]
        if (stored[:3] != (order_id, symbol, notional) or not isinstance(pending, dict)
                or any(pending.get(key) != value for key, value in intent.items())):
            return {**blocked, "reason": "PAPER_APPROVED_INTENT_MISMATCH"}
        if pending["status"] == "unknown":
            pending = settle(connection, client, pending, fractional=fractional,
                             formation=expected_positions is not None)
        if (expected_cash is not None and pending["status"] == "reconciled"
                and pending.get("cash_before") != decimal_text(expected_cash)):
            return {**blocked, "reason": "PAPER_APPROVED_INTENT_MISMATCH"}
        return pending

    if disputes.paper_held(connection, claims.connection, session):
        return {**blocked, "reason": "PLAN_DISPUTED"}
    if submission_deadline is not None and past_deadline(submission_deadline):
        return {**blocked, "reason": "PAPER_MARKET_WINDOW_ELAPSED"}
    if "asset_id" in intent and expected_cash is None:
        return {**blocked, "reason": "PAPER_BUY_BUDGET_UNCONFIRMED"}
    if expected_cash is not None and expected_cash < (required_cash or notional):
        return {**blocked, "reason": "INSUFFICIENT_CASH"}
    if cash_limit is not None and cash_limit < notional:
        return {**blocked, "reason": "INSUFFICIENT_CASH"}
    outstanding = outstanding_order_id(connection, order_id)
    if outstanding is not None:
        return {**blocked, "reason": ORDER_PENDING, "outstanding_client_order_id": outstanding}
    try:
        if fractional:
            from . import rc1_fractional_power

            account = rc1_fractional_power.for_buy(client, prior_equity, expected_cash, notional, cash_limit)
        else:
            account = (order_account(client, prior_equity) if "asset_id" in intent
                       else client.account(TradingAccount))
        if expected_cash is not None and account.cash != expected_cash:
            return {**blocked, "reason": "RC1_ACCOUNT_DISCREPANCY"}
        previous = existing_order(client, order_id)
        if previous is not None:
            return {**blocked, "reason": "PAPER_BUY_ALREADY_AT_BROKER", "broker_order_id": str(previous.id)}
        deadline = check_new_order(client, account, session, symbol, notional, new_position=new_position,
                                   starting=intent.get("starting_shares"), asset_id=intent.get("asset_id"),
                                   proposal=proposal, expected_positions=expected_positions)
    except (PaperReadBlocked, ValidationError) as error:
        return {**blocked, "reason": str(error) if isinstance(error, PaperReadBlocked) else "PAPER_RESPONSE_INVALID"}
    if submission_deadline is not None:
        deadline = min(deadline, submission_deadline)
    with disputes.dispatch(connection, claims.connection, session) as held:
        if held:
            return {**blocked, "reason": "PLAN_DISPUTED"}
        if (reason := intent_block(client)) is not None:
            return {**blocked, "reason": reason}
        if past_deadline(deadline):
            return {**blocked, "reason": "PAPER_MARKET_WINDOW_ELAPSED"}
        posting = None
        if fractional and expected_positions is not None and max_opening(client):
            def posting(realized):
                remaining = Fraction(account.cash) - realized
                rc1_fractional_power.wait_for_posting(client, prior_equity, account.cash, remaining, deadline)

        if fractional and isinstance(client, GuardedClient):
            try:
                client.opening_budget.before_fractional_buy(deadline, posting=posting is not None)
            except PaperReadBlocked as error:
                return {**blocked, "reason": str(error)}

        def prepare():
            with connection.transaction() if bind_account else nullcontext():
                if bind_account:
                    connection.execute(f"INSERT INTO {PAPER_ACCOUNT} (account_id) VALUES (%s)", (client.account_id,))
                record = {**intent, "cash_before": decimal_text(account.cash)}
                if expected_positions is not None:
                    from . import aegis_evidence

                    record["intent_at"] = aegis_evidence.intent_time()
                return save_intent(connection, record, shares=None, notional=notional, kind="paper_entry")

        pending, ready, claim = prepare_submission(connection, claims, prepare, lambda: past_deadline(deadline))
        if not ready:
            return pending
        result = settle(connection, client, pending, deadline=deadline, claim=claim, fractional=fractional,
                        formation=expected_positions is not None, posting=posting)
        if posting is not None and result["status"] == "reconciled":
            # An ordinary receipt is already durable. The cent exception waited before its proof.
            cost = realized_buy_cost(Decimal(result["filled_shares"]), Decimal(result["fill_price"]))
            if cost == notional:
                try:
                    posting(cost)
                except PaperReadBlocked as error:
                    return {**blocked, "reason": str(error)}
        return result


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
        return settle(connection, client, pending)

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
        deadline = check_new_order(client, account, session, symbol, NOTIONAL)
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

    return settle(connection, client, pending, deadline=deadline)


def run_paper_buy(dsn: str, session: date, symbol: str) -> dict:
    return run_paper_order(dsn, session, symbol, buy_once)
