"""Submit and reconcile full exits and approved reductions through Alpaca PAPER."""

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import partial
from hashlib import sha256
import re
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import ValidationError

from . import disputes
from .alpaca_paper import PaperClient, PaperReadBlocked
from .execution import INTENTS, ORDER_PENDING, PAPER_ACCOUNT, finish, outstanding_order_id, save_intent
from .paper_coordination import SubmissionClaims
from .paper_orders import (
    TERMINAL_WITHOUT_FULL_FILL, FillDecimal, MarketOrder, TradingAccount, check_market_and_asset, existing_order,
    fill_matches_session, lookup_order, past_deadline, prepare_submission, require_trading_enabled, run_paper_order,
    check_position_identity, confirm_acknowledged, intent_block, max_opening, order_account, submit_order,
)
from .planning import decimal_text


class SellOrder(MarketOrder):
    qty: FillDecimal


@dataclass(frozen=True)
class PaperExit:
    plan_request_id: str
    symbol: str
    shares: Decimal
    broker_key: str
    position_mismatch: str = "PAPER_POSITION_DIFFERS_FROM_BUY"
    bind_account: bool = False
    claims: SubmissionClaims | None = None
    submission_deadline: float | None = None
    retain: Decimal = Decimal(0)
    asset_id: str | None = None
    prior_equity: Decimal | None = None
    funding_cash: Decimal | None = None
    recheck_power: bool = False
    expected_positions: dict[str, tuple[str, Decimal]] | None = None


def planned_order_key(account_id: UUID, session: date, leg: str | None = None) -> str:
    base = f"paper-open-v1:{account_id}:{session.isoformat()}"
    return f"{base}:{leg}" if leg is not None else base


def exit_order_id(broker_key: str, previous_id: str | None = None) -> str:
    key = f"paper-exit-v1:{previous_id}" if previous_id else broker_key
    return f"paper-{sha256(key.encode()).hexdigest()[:40]}"


def position_shares(client: PaperClient, symbol: str, asset_id: str | None = None, *, expected_positions=None) -> Decimal:
    rows = client.positions()
    if expected_positions is not None:
        actual = {p.symbol: (str(p.asset_id), p.shares) for p in rows if p.side == "long" and p.shares > 0}
        if len(actual) != len(rows) or actual != expected_positions:
            raise PaperReadBlocked("RC1_POSITION_DISCREPANCY")
    check_position_identity(rows, symbol, asset_id)
    positions = [position for position in rows if position.symbol == symbol]
    if not positions:
        return Decimal(0)
    if len(positions) != 1 or positions[0].side != "long" or positions[0].shares < 0:
        raise PaperReadBlocked("PAPER_POSITION_EVIDENCE_MISMATCH")
    return positions[0].shares


def sale_fill_matches(shares: Decimal, units: Decimal, broker: str) -> bool:
    return 0 <= units <= shares and (broker == "filled") == (units == shares)


def reconcile(connection, client: PaperClient, pending: dict, raw_order, *, max_sale=False) -> dict:
    if "max_completion" in pending:
        return {**pending, "reason": "PAPER_FILL_SESSION_MISMATCH"}
    if raw_order is None:
        return {**pending, "reason": "PAPER_ORDER_NOT_FOUND"}
    order = SellOrder.model_validate(raw_order)
    shares = Decimal(pending["shares"])
    filled = order.status == "filled"
    terminal = order.status in TERMINAL_WITHOUT_FULL_FILL
    if (not order.matches(pending, "sell", max_wire=raw_order if max_sale else None) or order.qty != shares
            or not sale_fill_matches(shares, order.filled_qty, order.status)):
        return {**pending, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}
    if filled and not fill_matches_session(order.filled_at, pending["target_session"]):
        return {**pending, "reason": "PAPER_FILL_SESSION_MISMATCH"}
    if max_sale:
        from . import aegis_evidence

        if not aegis_evidence.unique_ack(connection, pending, order.id):
            return {**pending, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}
        if filled and not aegis_evidence.times(
                pending["target_session"], order.filled_at, intent=pending.get("intent_at"), wire=raw_order):
            return {**pending, "reason": "PAPER_FILL_SESSION_MISMATCH"}

    result = order.evidence(pending)
    if max_sale and (filled or result.get("status") == "partial"):
        wire = raw_order.get("filled_avg_price")
        if isinstance(wire, str) and re.fullmatch(r"[0-9]+\.[0-9]{6}", wire):
            result["average_wire"] = wire
    if filled:
        result["filled_at"] = order.filled_at
    if filled or terminal:
        saved = dict(result, status="unknown", reason="PAPER_POSITION_UNCONFIRMED")
        saved.pop("remaining_shares", None)
        if saved != pending:
            finish(connection, saved)
        try:
            remaining = position_shares(client, pending["security_id"], pending.get("asset_id"))
        except (PaperReadBlocked, ValidationError) as error:
            reason = str(error) if isinstance(error, PaperReadBlocked) else "PAPER_RESPONSE_INVALID"
            return dict(saved, reason=reason)
        pending = saved
        result["remaining_shares"] = decimal_text(remaining)
        expected = Decimal(pending.get("retained_shares", "0")) + shares - order.filled_qty
        if remaining != expected:
            result["status"] = "unknown"
            result["reason"] = "PAPER_POSITION_STILL_OPEN" if expected == 0 else "PAPER_POSITION_EVIDENCE_MISMATCH"
        elif filled:
            result["status"] = "reconciled"
            del result["reason"]
    return finish(connection, result) if result != pending else pending


def settle(connection, client: PaperClient, pending: dict, *, deadline: float | None = None,
           claim=None, max_sale=False) -> dict:
    order_id = pending["client_order_id"]
    try:
        if deadline is not None:
            raw, refused = submit_order(client, deadline, {
                "client_order_id": order_id, "symbol": pending["security_id"], "side": "sell",
                "qty": pending["shares"], "type": "market", "time_in_force": "day",
            }, claim=claim)
            if refused is not None:
                return refused
        else:
            client.account()
            raw = lookup_order(client, order_id)
        result = reconcile(connection, client, pending, raw, max_sale=max_sale)
    except (PaperReadBlocked, ValidationError) as error:
        reason = str(error) if isinstance(error, PaperReadBlocked) else "PAPER_RESPONSE_INVALID"
        return {**pending, "reason": reason}
    if deadline is None:
        return result
    return confirm_acknowledged(client, deadline, result, lambda saved, raw: reconcile(
        connection, client, saved, raw, max_sale=max_sale))


def submit_exit(connection, client: PaperClient, session: date, plan: PaperExit, expected: Decimal,
                *, resume_after: str | None = None, unsent: dict | None = None) -> dict:
    day = session.isoformat()
    symbol = plan.symbol
    blocked = {"target_session": day, "status": "blocked"}
    order_id = exit_order_id(plan.broker_key, resume_after)
    if plan.claims is not None and disputes.paper_held(connection, plan.claims.connection, session):
        return {**blocked, "reason": "PLAN_DISPUTED"}
    if plan.submission_deadline is not None and past_deadline(plan.submission_deadline):
        return {**blocked, "reason": "PAPER_MARKET_WINDOW_ELAPSED"}
    outstanding = outstanding_order_id(connection, order_id)
    if outstanding is not None:
        return {**blocked, "reason": ORDER_PENDING, "outstanding_client_order_id": outstanding}
    try:
        if plan.funding_cash is not None or plan.recheck_power:
            from . import rc1_fractional_power

            if plan.funding_cash is not None:
                rc1_fractional_power.read(client, plan.prior_equity, plan.funding_cash)
            else:
                rc1_fractional_power.recheck_sale(client, plan.prior_equity)
        elif plan.asset_id is not None:
            order_account(client, plan.prior_equity)
        else:
            require_trading_enabled(client.account(TradingAccount))
        found = existing_order(client, order_id)
        if found is not None:
            return {**blocked, "reason": "PAPER_SELL_ALREADY_AT_BROKER", "client_order_id": order_id,
                    "broker_order_id": str(found.id)}
        if plan.expected_positions is not None:
            deadline = check_market_and_asset(client, session, symbol, plan.asset_id, formation=True)
        else:
            deadline = check_market_and_asset(client, session, symbol, plan.asset_id)
        if plan.submission_deadline is not None:
            deadline = min(deadline, plan.submission_deadline)
        if client.open_orders():
            return {**blocked, "reason": "PAPER_OPEN_ORDERS_EXIST"}
        if plan.expected_positions is not None:
            shares = position_shares(client, symbol, plan.asset_id, expected_positions=plan.expected_positions)
        else:
            shares = position_shares(client, symbol, plan.asset_id)
        if expected <= 0 or shares != expected + plan.retain:
            reason = "PAPER_POSITION_DIFFERS_FROM_REMAINDER" if resume_after else plan.position_mismatch
            return {**blocked, "reason": reason}
    except (PaperReadBlocked, ValidationError) as error:
        reason = str(error) if isinstance(error, PaperReadBlocked) else "PAPER_RESPONSE_INVALID"
        return {**blocked, "reason": reason}

    gate = disputes.dispatch(connection, plan.claims.connection, session) if plan.claims else nullcontext(False)
    with gate as held:
        if held:
            return {**blocked, "reason": "PLAN_DISPUTED"}
        if (reason := intent_block(client)) is not None:
            return {**blocked, "reason": reason}
        if past_deadline(deadline):
            return {**blocked, "reason": "PAPER_MARKET_WINDOW_ELAPSED"}
        if plan.expected_positions is not None and max_opening(client):
            try:
                client.opening_budget.before_max_sale(deadline)
            except PaperReadBlocked as error:
                return {**blocked, "reason": str(error)}

        def prepare():
            if unsent is None:
                intent = {"target_session": day, "plan_request_id": plan.plan_request_id, "security_id": symbol,
                          "client_order_id": order_id, "shares": decimal_text(expected)}
                if plan.asset_id:
                    intent["asset_id"] = plan.asset_id
                if plan.expected_positions is not None:
                    from . import aegis_evidence

                    intent["intent_at"] = aegis_evidence.intent_time()
                    intent["starting_shares"] = decimal_text(expected + plan.retain)
                if plan.retain:
                    intent["retained_shares"] = decimal_text(plan.retain)
                if resume_after:
                    intent["previous_client_order_id"] = resume_after
                if plan.claims is not None:
                    intent["plan_approval_id"] = plan.claims.approval_id
                with connection.transaction() if plan.bind_account else nullcontext():
                    if plan.bind_account:
                        connection.execute(f"INSERT INTO {PAPER_ACCOUNT} (account_id) VALUES (%s)", (client.account_id,))
                    return save_intent(connection, intent, shares=expected, notional=None, kind="paper_exit",
                                       previous_order_id=resume_after)
            pending = {**unsent, "target_session": day, "status": "unknown", "reason": "RECONCILIATION_REQUIRED"}
            updated = connection.execute(f"""
                UPDATE {INTENTS} SET result = %s WHERE client_order_id = %s AND kind = 'paper_exit' AND result = %s
            """, (Jsonb(pending), order_id, Jsonb(unsent)))
            if updated.rowcount != 1:
                raise RuntimeError("The unsent exit changed before retry")
            return pending

        pending, ready, claim = prepare_submission(connection, plan.claims, prepare, lambda: past_deadline(deadline),
                                                   check_before_claim=True)
        return settle(connection, client, pending, deadline=deadline, claim=claim,
                      max_sale=plan.expected_positions is not None) if ready else pending


def sell_once(connection, client: PaperClient, session: date, symbol: str, *, resume_after: str | None = None) -> dict:
    blocked = {"target_session": session.isoformat(), "status": "blocked"}
    rows = connection.execute(f"""
        SELECT paper.account_id, opened.result FROM {PAPER_ACCOUNT} AS paper
        LEFT JOIN {INTENTS} AS opened ON opened.kind = 'opening'
        LIMIT 2
    """).fetchall()
    if len(rows) != 1:
        return {**blocked, "reason": "PAPER_BUY_JOURNAL_MISSING_OR_AMBIGUOUS"}
    account_id, buy = rows[0]
    if account_id != client.account_id:
        return {**blocked, "reason": "PAPER_JOURNAL_ACCOUNT_MISMATCH"}
    if buy is None or buy["status"] != "reconciled" or "notional" not in buy or buy["security_id"] != symbol:
        return {**blocked, "reason": "PAPER_BUY_NOT_RECONCILED_FOR_SYMBOL"}
    plan = PaperExit(buy["plan_request_id"], symbol, Decimal(buy["filled_shares"]),
                     f"paper-exit-v1:{buy['client_order_id']}")
    return execute_exit(connection, client, session, plan, resume_after=resume_after)


def confirmed_remainder(prior: dict, plan: PaperExit) -> Decimal | None:
    if (prior["status"] not in {"partial", "blocked"} or not prior.get("broker_order_id")
            or prior.get("broker_status") not in TERMINAL_WITHOUT_FULL_FILL
            or (plan.claims is not None and prior.get("plan_approval_id") != plan.claims.approval_id)):
        return None
    expected = Decimal(prior["shares"]) - Decimal(prior.get("filled_shares", "0"))
    if (expected <= 0 or prior.get("retained_shares") != (decimal_text(plan.retain) if plan.retain else None)
            or (plan.retain and "remaining_shares" not in prior)
            or ("remaining_shares" in prior and Decimal(prior["remaining_shares"]) != expected + plan.retain)):
        return None
    return expected


def execute_exit(connection, client: PaperClient, session: date, plan: PaperExit,
                 *, resume_after: str | None = None) -> dict:
    blocked = {"target_session": session.isoformat(), "status": "blocked"}
    if (not plan.retain.is_finite() or plan.retain < 0
            or plan.retain and (plan.claims is None or plan.retain.as_tuple().exponent < -9)):
        return {**blocked, "reason": "PAPER_INVALID_RETAINED_SHARES"}
    prior = None
    if resume_after is None:
        tails = connection.execute(f"""
            SELECT exit.result, prior.result FROM {INTENTS} AS exit
            LEFT JOIN {INTENTS} AS prior ON prior.client_order_id = exit.previous_order_id
            WHERE exit.plan_request_id = %s AND exit.kind = 'paper_exit' AND exit.security_id = %s AND NOT EXISTS (
                SELECT 1 FROM {INTENTS} AS successor WHERE successor.plan_request_id = exit.plan_request_id
                    AND successor.kind = 'paper_exit' AND successor.previous_order_id = exit.client_order_id
            ) LIMIT 2
        """, (plan.plan_request_id, plan.symbol)).fetchall()
        if len(tails) > 1:
            return {**blocked, "reason": "PAPER_SELL_JOURNAL_AMBIGUOUS"}
        existing, prior = tails[0] if tails else (None, None)
    else:
        links = connection.execute(f"""
            SELECT prior.result, successor.result FROM {INTENTS} AS prior
            LEFT JOIN {INTENTS} AS successor ON successor.plan_request_id = prior.plan_request_id
                AND successor.kind = 'paper_exit' AND successor.previous_order_id = prior.client_order_id
            WHERE prior.plan_request_id = %s AND prior.kind = 'paper_exit' AND prior.security_id = %s AND prior.client_order_id = %s
        """, (plan.plan_request_id, plan.symbol, resume_after)).fetchone()
        if links is None:
            return {**blocked, "reason": "PAPER_SELL_PREDECESSOR_MISSING"}
        prior, existing = links
    if prior is not None:
        resume_after = prior["client_order_id"]
        expected = confirmed_remainder(prior, plan)
        if expected is None:
            return {**blocked, "reason": "PAPER_SELL_REMAINDER_UNCONFIRMED"}
    else:
        expected = plan.shares

    if existing is not None:
        if plan.claims is not None and (existing.get("plan_approval_id") != plan.claims.approval_id
                or existing["client_order_id"] != exit_order_id(plan.broker_key, resume_after)
                or existing.get("asset_id") != plan.asset_id
                or existing.get("retained_shares") != (decimal_text(plan.retain) if plan.retain else None)
                or existing["security_id"] != plan.symbol or Decimal(existing["shares"]) != expected):
            return {**blocked, "reason": "PAPER_APPROVED_INTENT_MISMATCH"}
        if existing["status"] == "unknown":
            return settle(connection, client, existing, max_sale=plan.expected_positions is not None)
        if (existing["status"] == "blocked" and existing["reason"] == "PAPER_MARKET_WINDOW_ELAPSED"
                and "broker_order_id" not in existing):
            return submit_exit(connection, client, session, plan, expected, resume_after=resume_after, unsent=existing)
        return existing
    return submit_exit(connection, client, session, plan, expected, resume_after=resume_after)


def run_paper_sell(dsn: str, session: date, symbol: str, *, resume_after: str | None = None) -> dict:
    return run_paper_order(dsn, session, symbol, partial(sell_once, resume_after=resume_after))
