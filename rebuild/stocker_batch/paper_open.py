"""Approve and execute one full exit from a committed plan on PAPER."""

from contextlib import nullcontext
from datetime import date
from decimal import Decimal, DecimalException, localcontext
import re

import psycopg
from pydantic import ValidationError

from . import disputes, paper_coordination as coordination, rc1_funding, rc1_posted
from .alpaca_paper import PaperClient, PaperReadBlocked
from .execution import INTENTS, PAPER_ACCOUNT, PREFLIGHT, OpeningPlan, has_opening_intents, record_preflight
from .paper_buy import execute_planned_buy
from .paper_orders import GuardedClient, intent_block, past_deadline, run_paper_session, valid_paper_symbol
from .paper_sell import PaperExit, execute_exit, exit_order_id, planned_order_key
from .planning import ALPACA_CLOSE_SOURCE, CloseInput, closing_calendar, decimal_text
from .postgres import TABLE as PLANS, alpaca_capture_id, captured_plan_matches
from .qualification_plan import QualificationPlan
from .v3_allocation import BILL

PAPER_PLAN_VERSION = "held-close-v2"


def load_plan(connection, client: PaperClient, session: date, plan_id: str, *,
              alpaca_close_session: date | None = None) -> QualificationPlan | dict:
    blocked = {"target_session": session.isoformat(), "plan_request_id": plan_id, "status": "blocked"}
    row = connection.execute(f"""
        SELECT target_session, result, frozen_input, (SELECT account_id FROM {PAPER_ACCOUNT})
        FROM {PLANS} WHERE request_id = %s
    """, (plan_id,)).fetchone()
    if row is None:
        return {**blocked, "reason": "NO_SAVED_PLAN"}
    target, saved, frozen, account_id = row
    if (not isinstance(saved, dict) or saved.get("status") != "planned"
            or saved.get("request_id") != plan_id or saved.get("planner_version") != PAPER_PLAN_VERSION):
        return {**blocked, "reason": "INVALID_SAVED_PLAN"}
    try:
        plan = OpeningPlan.model_validate(saved.get("plan"))
    except ValidationError:
        return {**blocked, "reason": "INVALID_SAVED_PLAN"}
    snapshot = frozen.get("snapshot") if isinstance(frozen, dict) else None
    prior = frozen.get("prior") if isinstance(frozen, dict) else None
    dividend_plan = ("shadow_receivables" in saved["plan"]
                     or (isinstance(snapshot, dict) and bool(snapshot.get("corporate_actions")))
                     or (isinstance(prior, dict) and bool(prior.get("pending_dividends"))))
    if dividend_plan and (not isinstance(snapshot, dict) or snapshot.get("source") != ALPACA_CLOSE_SOURCE):
        return {**blocked, "reason": "OFFLINE_DIVIDEND_PLAN"}
    if target != session or plan.target_session != session:
        return {**blocked, "reason": "PLAN_SESSION_MISMATCH"}
    has_paper_metadata = isinstance(frozen, dict) and ("paper_share_balances" in frozen or "admission_candidate" in frozen)
    candidate = None
    if alpaca_close_session is not None or has_paper_metadata or dividend_plan:
        try:
            capture = CloseInput.model_validate(frozen)
        except ValueError:
            return {**blocked, "reason": "PAPER_MORNING_CAPTURE_INVALID"}
        if (capture.snapshot.source != ALPACA_CLOSE_SOURCE
                or (alpaca_close_session is not None and capture.snapshot.session != alpaca_close_session)):
            return {**blocked, "reason": "PAPER_MORNING_CAPTURE_INVALID"}
        candidate = capture.admission_candidate
        expected_buy = {candidate} if candidate is not None else set()
        if (candidate is not None or alpaca_close_session is not None) and plan.buys.keys() != expected_buy:
            return {**blocked, "reason": "PAPER_ADMISSION_CAPTURE_MISMATCH"}
        if capture.paper_share_balances:
            plan = plan.model_copy(update={"exits": capture.paper_exit_sizes(plan.exits)})
    pinned = isinstance(frozen, dict) and ("plan_digest" in frozen or "ranking" in frozen)
    if alpaca_close_session is not None or pinned or has_paper_metadata or dividend_plan:
        if alpaca_capture_id(frozen) != plan_id:
            return {**blocked, "reason": "PAPER_MORNING_CAPTURE_INVALID"}
        if (dividend_plan and "plan_digest" not in frozen) or not captured_plan_matches(frozen, saved["plan"]):
            return {**blocked, "reason": "PAPER_CAPTURE_PLAN_MISMATCH"}
    if account_id is not None and account_id != client.account_id:
        return {**blocked, "reason": "PAPER_JOURNAL_ACCOUNT_MISMATCH"}
    if plan.buys.keys() & plan.exits.keys():
        return {**blocked, "reason": "PAPER_PLAN_SIDE_CONFLICT"}
    if any(not valid_paper_symbol(symbol) for symbol in plan.buys.keys() | plan.exits.keys()):
        return {**blocked, "reason": "PAPER_SYMBOL_INVALID"}
    if any(notional % Decimal("0.01") for notional in plan.buys.values()):
        return {**blocked, "reason": "PAPER_BUY_NOTIONAL_PRECISION"}
    if account_id is None:
        used, = connection.execute(f"""
            SELECT EXISTS (SELECT 1 FROM {INTENTS}) OR EXISTS (SELECT 1 FROM {PREFLIGHT})
        """).fetchone()
        if used:
            return {**blocked, "reason": "PAPER_JOURNAL_ALREADY_IN_USE"}

    return QualificationPlan(saved, plan, account_id is None, candidate)


def record_no_trade(connection, coordinator, client: PaperClient, session: date, day: dict, *,
                    bind_account: bool, submission_deadline: float | None) -> dict:
    plan_id = day["plan_request_id"]
    blocked = {**day, "status": "blocked"}
    if has_opening_intents(connection, session, plan_id, paper=True):
        return {**blocked, "reason": "OPENING_NO_TRADE_REQUIRED"}

    result = {**day, "status": "no_trade"}
    receipt = {**result, "paper_account_id": str(client.account_id)}
    stored = connection.execute(f"""
        SELECT result FROM {PREFLIGHT} WHERE target_session = %s AND plan_request_id = %s
    """, (session, plan_id)).fetchone()
    if stored is not None:
        return result if stored[0] == receipt else {**blocked, "reason": "PAPER_OPEN_RECEIPT_MISMATCH"}

    with disputes.dispatch(connection, coordinator, session) as held:
        if held:
            return {**blocked, "reason": "PLAN_DISPUTED"}
        try:
            client.account()
            with connection.transaction():
                if bind_account:
                    connection.execute(f"INSERT INTO {PAPER_ACCOUNT} (account_id) VALUES (%s)", (client.account_id,))
                record_preflight(connection, session, plan_id, receipt)
                if isinstance(client, GuardedClient):
                    # A new receipt can authorize continuation. Include any wait for the insert.
                    client.guard()
                    if submission_deadline is None or past_deadline(submission_deadline):
                        raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
        except PaperReadBlocked as error:
            return {**blocked, "reason": str(error)}
        except ValidationError:
            return {**blocked, "reason": "PAPER_RESPONSE_INVALID"}
        return result


def approval_for(journal, coordinator, client: PaperClient, session: date, selected: QualificationPlan,
                 *, deadline: float | None = None) -> str | dict:
    blocked = {"target_session": session.isoformat(), "plan_request_id": selected.saved["request_id"], "status": "blocked"}
    with disputes.approval_lock(journal, coordinator):
        if coordination.dedicated(journal) or coordination.dedicated(coordinator):
            return {**blocked, "reason": "RC1_DEDICATED_JOURNAL"}
        prior = coordination.find_session_approval(coordinator, client.account_id, session)
        if prior is not None:
            if not coordination.approval_matches(prior, selected.saved, client.account_id, session):
                if prior.plan_request_id != selected.saved["request_id"]:
                    disputes.record(coordinator, session, prior.plan_request_id, selected.saved["request_id"], selected.saved)
                reason = "PAPER_APPROVAL_CONFLICT" if deadline is None else "PAPER_PLAN_APPROVAL_MISMATCH"
                return {**blocked, "reason": reason}
            # A scheduled restart needs the original approval to reconcile attempted legs.
            if deadline is not None:
                return prior.approval_id
        if disputes.paper_held(journal, coordinator, session):
            return {**blocked, "reason": "PLAN_DISPUTED"}
        if prior is not None:
            return prior.approval_id
        if deadline is not None and (selected.plan.exits or selected.plan.buys) and past_deadline(deadline):
            return {**blocked, "reason": "PAPER_MARKET_WINDOW_ELAPSED"}
        approval_id = coordination.approve(coordinator, selected.saved, client.account_id, session)
        return approval_id or {**blocked, "reason": "PAPER_APPROVAL_CONFLICT"}


def approve_once(connection, client: PaperClient, coordinator_dsn: str, session: date, plan_id: str) -> dict:
    selected = load_plan(connection, client, session, plan_id)
    if isinstance(selected, dict):
        return selected
    day = {"target_session": session.isoformat(), "plan_request_id": plan_id}
    try:
        with coordination.connect(coordinator_dsn) as coordinator:
            approval_id = approval_for(connection, coordinator, client, session, selected)
    except coordination.CoordinationUnavailable:
        return {**day, "status": "blocked", "reason": "PAPER_COORDINATOR_UNAVAILABLE"}
    if isinstance(approval_id, dict):
        return approval_id
    exits = {symbol: decimal_text(shares) for symbol, shares in selected.plan.exits.items()}
    result = {**day, "status": "approved", "plan_approval_id": approval_id, "exits": exits}
    if selected.plan.buys:
        result["buys"] = selected.saved["plan"]["buys"]
    return result


def cash_after_buy(limit: Decimal | None, result: dict, *, fractional=False) -> Decimal | None:
    try:
        before, shares, price, notional = (Decimal(result[key]) for key in ("cash_before", "filled_shares", "fill_price", "notional"))
        if any(not value.is_finite() or value <= 0 for value in (before, shares, price, notional)):
            return None
        with localcontext() as context:
            context.prec = 64
            remaining = rc1_funding.remaining_limit(limit, before, notional, shares * price)
            return remaining - 1 if fractional else remaining
    except (KeyError, DecimalException, TypeError, ValueError):
        return None


def _posted_buys(connection, client, coordinator, selected, approval_id, details, receipts, deadline, recovery_symbol):
    """Freeze the posted dollars once. An interrupted order can only use its original terms."""
    if recovery_symbol is not None:
        if receipts.get(recovery_symbol, {}).get("status") != "unknown":
            raise PaperReadBlocked("PAPER_RECOVERY_INTENT_MISMATCH")
        return rc1_posted.funded(connection, selected, approval_id, details, receipts, lookup_symbol=recovery_symbol)

    from . import rc1_fractional_power, rc1_paper_inputs

    session = selected.plan.target_session
    proposal = selected.saved["proposal"]

    def authorize():
        if (reason := intent_block(client)) is not None:
            raise PaperReadBlocked(reason)
        if deadline is None or past_deadline(deadline):
            raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")

    def read_power(cash):
        authorize()
        if "testudo_band" in proposal or proposal.get("aegis_paper") == "continuation/1" and selected.plan.exits:
            from . import rc1_supervised, rc1_targets

            account = rc1_targets.Account.model_validate(proposal["account"])
            completed, observed = rc1_supervised._progress(connection, client, account, selected, approval_id)
            if completed != len(selected.plan.exits) or observed.cash != cash:
                raise PaperReadBlocked("RC1_FUNDING_DISCREPANCY")
        opened = closing_calendar(session).session_open(session).to_pydatetime()
        rc1_paper_inputs._check_clock(client, session, opened, resize="valuation" in proposal)
        power = rc1_fractional_power.read(client, Decimal(proposal["account"]["prior_equity"]), cash)
        authorize()
        return power

    with disputes.dispatch(connection, coordinator, session) as held:
        if held:
            raise PaperReadBlocked("PLAN_DISPUTED")
        return rc1_posted.funded(connection, selected, approval_id, details, receipts,
                                 read_power=read_power, before_commit=authorize)


def execute_approved(connection, client: PaperClient, coordinator, session: date, selected: QualificationPlan,
                     approval_id: str, *, resume_after: str | None = None, submission_deadline: float | None = None,
                     recovery_symbol: str | None = None, planning_dsn: str | None = None,
                     verified_prefix: tuple[int, Decimal] | None = None) -> dict:
    plan_id = selected.saved["request_id"]
    day = {"target_session": session.isoformat(), "plan_request_id": plan_id, "plan_approval_id": approval_id}
    exits, buys = selected.plan.exits, selected.plan.buys
    details = {}
    if selected.rc1:
        from .rc1_preview import verified_legs

        if "testudo_origin" in selected.saved["proposal"] and not (recovery_symbol and submission_deadline == 0):
            from .testudo_engine import require_guarded
            require_guarded(planning_dsn, client)

        details = verified_legs(coordinator, client.account_id, session, selected, approval_id)
        if details is None:
            return {**day, "status": "blocked", "reason": "RC1_PREVIEW_MISMATCH"}
        if selected.saved.get("status") == "rc1_supervised" and coordinator.execute(f"""
            SELECT FROM {coordination.APPROVALS} WHERE approval_id=%s AND rc1_review IS NULL AND rc1_cash_digest IS NULL
        """, (approval_id,)).fetchone() is None:
            return {**day, "status": "blocked", "reason": "RC1_OPENING_CLOSED"}
    count = len(exits) + len(buys)
    funded = selected.rc1 and "funding" in selected.saved["proposal"]
    fractional = funded and rc1_posted.active(selected)
    positions = None
    if selected.rc1 and selected.saved["proposal"].get("aegis_paper") == "formation/1":
        # This route starts flat. Every later position must be explained by an
        # earlier funded buy in this invocation, including before the BIL leg.
        if exits or selected.saved["proposal"]["account"]["balances"] or not fractional:
            raise PaperReadBlocked("AEGIS_PAPER_HELD")
        positions = {}
    elif selected.rc1 and selected.saved["proposal"].get("aegis_paper") == "continuation/1":
        account = selected.saved["proposal"]["account"]
        if buys and not fractional:
            raise PaperReadBlocked("AEGIS_PAPER_HELD")
        positions = {name: (account["assets"][name], Decimal(qty)) for name, qty in account["balances"].items()}
    if recovery_symbol is not None and (recovery_symbol not in exits and recovery_symbol not in buys
                                        or fractional and submission_deadline != 0):
        return {**day, "status": "blocked", "reason": "PAPER_RECOVERY_INTENT_MISMATCH"}

    def guard():
        if selected.saved.get("status") != "rc1_supervised":
            return nullcontext()
        if recovery_symbol is not None and submission_deadline == 0:
            return nullcontext()
        from .rc1_paper_check import planning_guard
        return planning_guard(planning_dsn, session)

    if count == 0:
        with guard():
            return record_no_trade(connection, coordinator, client, session, day, bind_account=selected.bind_account,
                                   submission_deadline=submission_deadline)

    resume_symbol = None
    if resume_after is not None:
        prior = connection.execute(f"""
            SELECT security_id FROM {INTENTS} WHERE client_order_id = %s AND plan_request_id = %s AND kind = 'paper_exit'
        """, (resume_after, plan_id)).fetchone()
        if prior is None or prior[0] not in exits:
            return {**day, "status": "blocked", "reason": "PAPER_SELL_PREDECESSOR_MISSING"}
        resume_symbol = prior[0]

    results = []
    bind_account = selected.bind_account
    prior_equity = (Decimal(selected.saved["proposal"]["account"]["prior_equity"])
                    if selected.rc1 and recovery_symbol is None else None)
    claims = coordination.SubmissionClaims(coordinator, approval_id)
    first_sale, funding_cash = -1, None
    if fractional and exits and recovery_symbol is None:
        first_sale, funding_cash = verified_prefix or (0, Decimal(selected.saved["proposal"]["account"]["cash"]))
    if positions is not None and exits and recovery_symbol is None:
        funding_cash = Decimal(selected.saved["proposal"]["account"]["cash"])
    for index, (symbol, shares) in enumerate(sorted(exits.items())):
        if recovery_symbol is not None and symbol != recovery_symbol:
            continue
        key = planned_order_key(client.account_id, session, f"sell:{symbol}" if count > 1 else None)
        exit_plan = PaperExit(plan_id, symbol, shares, key, position_mismatch="PAPER_POSITION_DIFFERS_FROM_PLAN",
                              bind_account=bind_account, claims=claims, submission_deadline=submission_deadline,
                              retain=Decimal(details.get(symbol, {}).get("retain", "0")),
                              asset_id=details.get(symbol, {}).get("asset_id"), prior_equity=prior_equity,
                              funding_cash=funding_cash if positions is not None or index == first_sale else None,
                              recheck_power=0 <= first_sale < index, expected_positions=positions)
        with guard():
            outcome = execute_exit(connection, client, session, exit_plan,
                                   resume_after=resume_after if resume_symbol == symbol else None)
        if positions is not None and outcome["status"] == "reconciled" and recovery_symbol is None:
            from . import rc1_fractional_power, rc1_reconcile

            balances = {name: qty for name, (_, qty) in positions.items()}
            if outcome.get("broker_status") != "filled" or outcome.get("security_id") != symbol:
                return {**day, **outcome, "status": "unknown", "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}
            before = funding_cash
            with localcontext() as ctx:
                ctx.prec = 64
                funding_cash += rc1_reconcile.apply_receipt(details[symbol], outcome, balances)
            if verified_prefix is None or index >= verified_prefix[0]:
                try:
                    rc1_fractional_power.wait_for_posting(client, prior_equity, before, funding_cash, submission_deadline)
                except PaperReadBlocked as error:
                    return {**day, "status": "blocked", "reason": str(error)}
            positions = {name: (positions[name][0], qty) for name, qty in balances.items()}
        if count == 1 or recovery_symbol is not None:
            return {**day, **outcome}
        results.append(outcome)
        if outcome["status"] != "reconciled":
            return {**day, **outcome, "orders": results}
        bind_account = False

    expected = required = None
    if funded:
        # A recovery lookup skips earlier legs. Derive the original terms
        # from their journal entries, never from today's remaining cash.
        receipts = connection.execute(f"""
            SELECT security_id, result FROM {INTENTS} WHERE plan_request_id=%s
        """, (plan_id,)).fetchall()
        if len(dict(receipts)) != len(receipts):
            raise PaperReadBlocked("RC1_FUNDING_DISCREPANCY")
        if fractional:
            with guard():
                details = _posted_buys(connection, client, coordinator, selected, approval_id, details,
                                       dict(receipts), submission_deadline, recovery_symbol)
            buys = {name: buys[name] for name in rc1_posted.sequence(selected, details) if name in buys}
        else:
            details = rc1_funding.funded_legs(selected, details, dict(receipts), opening=True,
                                              lookup_symbol=recovery_symbol if submission_deadline == 0 else None)
    elif selected.rc1 and buys and recovery_symbol is None:
        expected = rc1_funding.cash_after_sales(selected, details, {r["security_id"]: r for r in results})
        required = sum(buys.values())

    cash_limit = expected
    order = buys.items() if selected.rc1 else sorted(buys.items())
    for index, (symbol, notional) in enumerate(order, 1):
        if recovery_symbol is not None and symbol != recovery_symbol:
            continue
        key = planned_order_key(client.account_id, session, f"buy:{symbol}" if count > 1 else None)
        intent = {**day, "security_id": symbol, "notional": decimal_text(notional), "client_order_id": exit_order_id(key)}
        proposal = None
        if selected.rc1:
            intent.update(starting_shares=details[symbol]["starting_shares"], asset_id=details[symbol]["asset_id"])
            if (selected.saved["status"] == "rc1_supervised" and symbol != BILL
                    and Decimal(intent["starting_shares"]) == 0):
                proposal = selected.saved["proposal"]
                if fractional:
                    proposal = dict(proposal, legs=[details[leg["symbol"]] for leg in proposal["legs"]])
        if funded:
            leg = details[symbol]
            intent.update(notional=leg["notional"], approved_notional=leg["approved_notional"])
            if not fractional or expected is None:
                expected = Decimal(leg["cash_before"])
            if fractional:
                # The receipt captures earlier fills on restart. Also account for fills in this call.
                maximum = Decimal(leg["group_limit"])
                cash_limit = maximum if cash_limit is None else min(cash_limit, maximum)
        with guard():
            outcome = execute_planned_buy(connection, client, session, intent, claims, bind_account=bind_account,
                                          submission_deadline=submission_deadline, cash_limit=cash_limit,
                                          expected_cash=expected, required_cash=required, prior_equity=prior_equity,
                                          proposal=proposal, fractional=fractional, expected_positions=positions,
                                          new_position=proposal is not None or symbol == selected.admission_candidate)
        if positions is not None and outcome["status"] == "reconciled":
            if (outcome.get("broker_status") != "filled" or outcome.get("asset_id") != details[symbol]["asset_id"]
                    or outcome.get("security_id") != symbol or cash_after_buy(None, outcome, fractional=True) is None):
                return {**day, **outcome, "status": "unknown", "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}
            with localcontext() as ctx:
                ctx.prec = 64
                total = Decimal(details[symbol]["starting_shares"]) + Decimal(outcome["filled_shares"])
            positions[symbol] = (details[symbol]["asset_id"], total)
        if count == 1 or recovery_symbol is not None:
            return outcome
        results.append(outcome)
        if outcome["status"] != "reconciled":
            return {**day, **outcome, "orders": results}
        if index < len(buys):
            cash_limit = cash_after_buy(cash_limit, outcome, fractional=fractional)
            if cash_limit is None:
                return {**day, "status": "blocked", "reason": "PAPER_BUY_BUDGET_UNCONFIRMED", "orders": results}
            if required is not None or fractional:
                # Posted cash uses actual gross cents. Keep the separate conservative limit above.
                with localcontext() as context:
                    context.prec = 64
                    expected -= round(Decimal(outcome["filled_shares"]) * Decimal(outcome["fill_price"]), 2)
                    if required is not None:
                        required -= notional
        bind_account = False
    return {**day, "status": "reconciled", "orders": results}


def open_once(connection, client: PaperClient, coordinator_dsn: str, session: date, approval_id: str,
              resume_after: str | None, *, submission_deadline: float | None = None, recovery_symbol: str | None = None) -> dict:
    day = {"target_session": session.isoformat()}
    match = re.fullmatch(r"([0-9a-f]{64})\.[0-9a-f]{64}", approval_id)
    if match is None:
        return {**day, "status": "blocked", "reason": "PAPER_APPROVAL_ID_INVALID"}
    plan_id = match[1]
    selected = load_plan(connection, client, session, plan_id)
    if isinstance(selected, dict):
        return selected
    day.update(plan_request_id=plan_id, plan_approval_id=approval_id)
    blocked = {**day, "status": "blocked"}
    try:
        with coordination.connect(coordinator_dsn) as coordinator:
            approval = coordination.find_approval(coordinator, approval_id)
            try:
                if coordination.dedicated(coordinator):
                    return {**blocked, "reason": "RC1_DEDICATED_JOURNAL"}
            except psycopg.Error:
                raise coordination.CoordinationUnavailable from None
            if approval is None:
                return {**blocked, "reason": "PAPER_APPROVAL_NOT_FOUND"}
            if not coordination.approval_matches(approval, selected.saved, client.account_id, session):
                return {**blocked, "reason": "PAPER_PLAN_APPROVAL_MISMATCH"}
            return execute_approved(connection, client, coordinator, session, selected, approval_id,
                                    resume_after=resume_after, submission_deadline=submission_deadline,
                                    recovery_symbol=recovery_symbol)
    except coordination.CoordinationUnavailable:
        return {**blocked, "reason": "PAPER_COORDINATOR_UNAVAILABLE"}


def run_paper_approve(dsn: str, coordinator_dsn: str, session: date, plan_id: str) -> dict:
    return run_paper_session(dsn, approve_once, coordinator_dsn, session, plan_id,
                             simulator_reason="PAPER_JOURNAL_ALREADY_IN_USE")


def run_paper_open(dsn: str, coordinator_dsn: str, session: date, approval_id: str,
                   *, resume_after: str | None = None) -> dict:
    return run_paper_session(dsn, open_once, coordinator_dsn, session, approval_id, resume_after)
