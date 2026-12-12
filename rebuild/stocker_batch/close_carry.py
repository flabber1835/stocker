"""Load the previous shadow book and verify the opening journal."""

from datetime import date
from decimal import Decimal, DecimalException
import os
from uuid import UUID

from . import paper_coordination as coordination
from .alpaca_paper import PAPER_BINDINGS, parse_nonzero_uuid
from .execution import (
    ACCOUNT_LOCK, INTENTS, PAPER_ACCOUNT, PAPER_INITIALIZED_SQL, PREFLIGHT, OpeningPlan, full_exit_matches, has_opening_intents,
    require_close_mode, require_reconciled_exit,
)
from .paper_orders import fill_matches_session
from .paper_sell import PaperExit, confirmed_remainder, exit_order_id, planned_order_key
from .planning import (
    ALPACA_CLOSE_SOURCE, VERSION, CloseInput, MarkedPosition, NetAssetValue,
    PlanningRefused, PriorState, SecurityID, Session, ShadowCash, decimal_text, require_settled, shadow_cash_after_sales,
)
from .postgres import TABLE, alpaca_capture_id


class SavedShadow(OpeningPlan):
    close_session: Session
    shadow_cash: ShadowCash
    shadow_nav: NetAssetValue
    holdings: dict[SecurityID, MarkedPosition]


def require_paper_account(bound_account: UUID | None) -> UUID:
    account_id = parse_nonzero_uuid(os.getenv(PAPER_BINDINGS[2], ""))
    if account_id is None:
        raise PlanningRefused("PAPER_ACCOUNT_ID_INVALID", "Configure the dedicated PAPER account ID")
    if bound_account != account_id:
        raise PlanningRefused("PAPER_JOURNAL_ACCOUNT_MISMATCH", "The planning journal must be bound to the configured PAPER account")
    return account_id


def require_paper_approval(dsn: str, session: date, saved: dict, account_id: UUID, approval_id: object,
                           *, order_ids: tuple[str, ...] = ()) -> None:
    if not isinstance(approval_id, str):
        raise PlanningRefused("PAPER_OPEN_RECEIPT_MISMATCH", "The opening receipt must name the PAPER approval")
    try:
        with coordination.connect(dsn) as coordinator:
            approval = coordination.find_approval(coordinator, approval_id)
            if approval is None or not coordination.approval_matches(approval, saved, account_id, session):
                raise PlanningRefused("PAPER_PLAN_APPROVAL_MISMATCH", "The opening receipt must pin the exact approved PAPER plan")
            if order_ids and not coordination.has_claims(coordinator, order_ids, approval_id):
                raise PlanningRefused("PAPER_EXIT_CLAIM_MISSING", "Each PAPER sell must have a claim for this approval")
    except coordination.CoordinationUnavailable:
        raise PlanningRefused("PAPER_COORDINATOR_UNAVAILABLE", "The PAPER approval could not be verified") from None


def verify_sell_chain(rows: dict, session: date, planned: PaperExit) -> list[tuple[str, str, UUID]]:
    verified = []
    previous = None
    shares = planned.shares
    day = session.isoformat()
    refused = PlanningRefused("OPENING_EXIT_UNCONFIRMED", "Each PAPER sell must be filled in the approved session with a zero position")
    while True:
        order_id = exit_order_id(planned.broker_key, previous)
        row = rows.pop(order_id, None)
        if row is None or row[:3] != (planned.symbol, shares, previous):
            raise refused
        result = row[3]
        expected = {"target_session": day, "plan_request_id": planned.plan_request_id, "client_order_id": order_id,
                    "security_id": planned.symbol, "shares": decimal_text(shares)}
        if (not isinstance(result, dict) or any(result.get(key) != value for key, value in expected.items())
                or result.get("previous_client_order_id") != previous):
            raise refused
        broker_id = parse_nonzero_uuid(result.get("broker_order_id"))
        if broker_id is None:
            raise refused
        approval = result.get("plan_approval_id")
        if not isinstance(approval, str):
            raise PlanningRefused("PAPER_OPEN_RECEIPT_MISMATCH", "The sell receipt must name the PAPER approval")
        verified.append((order_id, approval, broker_id))
        if full_exit_matches(result, session, planned.plan_request_id, order_id, planned.symbol, shares):
            if result.get("broker_status") != "filled" or not fill_matches_session(result.get("filled_at"), day):
                raise refused
            return verified
        try:
            remaining = confirmed_remainder(result, planned)
            filled = Decimal(result.get("filled_shares", "0"))
            if (remaining is None or not filled.is_finite() or filled < 0 or remaining > shares
                    or result.get("remaining_shares") != decimal_text(remaining)
                    or (result.get("broker_status") == "rejected" and filled != 0)):
                raise refused
        except (DecimalException, KeyError, ValueError, TypeError):
            raise refused from None
        shares, previous = remaining, order_id


def require_paper_exits(connection, dsn: str, session: date, saved: dict, bound_account: UUID | None,
                        exits: dict[str, Decimal]) -> None:
    plan_id = saved["request_id"]
    rows = connection.execute(f"""
        SELECT client_order_id, security_id, shares, previous_order_id, result FROM {INTENTS}
        WHERE plan_request_id = %s AND kind = 'paper_exit' AND notional IS NULL
    """, (plan_id,)).fetchall()
    if not rows:
        raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "The opening requires the original approved PAPER sell")
    account_id = require_paper_account(bound_account)
    by_id = {row[0]: row[1:] for row in rows}
    verified = []
    for symbol, shares in sorted(exits.items()):
        key = planned_order_key(account_id, session, f"sell:{symbol}" if len(exits) > 1 else None)
        verified.extend(verify_sell_chain(by_id, session, PaperExit(plan_id, symbol, shares, key)))
    order_ids, approvals, broker_ids = zip(*verified, strict=True)
    if len(set(approvals)) != 1:
        raise PlanningRefused("PAPER_PLAN_APPROVAL_MISMATCH", "All sell receipts must name the same approved PAPER plan")
    if (by_id or len(set(broker_ids)) != len(broker_ids)
            or has_opening_intents(connection, session, plan_id, paper=True, accepted_ids=order_ids)):
        raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "Resolve the other opening orders before resuming the close")
    require_paper_approval(dsn, session, saved, account_id, approvals[0], order_ids=order_ids)


def resume_close(
    connection, session: date, previous: date, *, paper_coordinator_dsn: str | None = None,
) -> tuple[str, PriorState, tuple[str, ...]]:
    # Keep the opening journal stable through publication of the next plan.
    connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", ACCOUNT_LOCK)
    row = connection.execute(f"""
        SELECT closed.request_id, closed.frozen_input, closed.result, opened.result,
               (SELECT account_id FROM {PAPER_ACCOUNT}), {PAPER_INITIALIZED_SQL}
        FROM {TABLE} AS closed
        LEFT JOIN {PREFLIGHT} AS opened
            ON opened.target_session = closed.target_session AND opened.plan_request_id = closed.request_id
        WHERE closed.target_session = %s
    """, (session,)).fetchone()
    if row is None:
        raise PlanningRefused("PRIOR_CLOSE_MISSING", "The immediately preceding close has no saved plan")
    plan_id, frozen, saved, opened, account_id, paper_initialized = row
    paper = paper_coordinator_dsn is not None
    if not paper:
        paper_initialized = paper_initialized or account_id is not None or (isinstance(opened, dict) and "paper_account_id" in opened)
    require_close_mode(paper_initialized, paper=paper)
    try:
        if (not isinstance(saved, dict) or saved.get("status") != "planned" or saved.get("planner_version") != VERSION
                or saved.get("request_id") != plan_id):
            raise ValueError("Invalid preceding result")
        source = CloseInput.model_validate(frozen)
        plan = SavedShadow.model_validate(saved.get("plan"))
        opening_prices = source.opening_prices()
        expected_holdings = source.prior.positions.keys() - opening_prices.keys()
        if (source.snapshot.source != ALPACA_CLOSE_SOURCE or source.snapshot.session != previous
                or plan.close_session != previous or plan.target_session != session
                or plan.buys or not opening_prices.keys() <= source.prior.positions.keys()
                or plan.holdings.keys() != expected_holdings):
            raise ValueError("Incompatible preceding plan")
    except ValueError:
        raise PlanningRefused("PRIOR_CLOSE_INVALID", "The preceding plan is not an eligible Alpaca shadow close") from None

    if alpaca_capture_id(frozen) != plan_id:
        raise PlanningRefused("PRIOR_CLOSE_FINGERPRINT_MISMATCH", "The frozen input differs from the preceding plan's capture ID")

    prior = source.prior
    if opening_prices and plan.shadow_cash != shadow_cash_after_sales(prior, opening_prices):
        raise PlanningRefused("PRIOR_CLOSE_CASH_MISMATCH", "Saved shadow cash must include the frozen sale proceeds exactly once")

    opening_symbols = tuple(sorted(plan.exits))
    if plan.exits:
        if (not paper and len(plan.exits) != 1) or len(plan.exits) >= len(plan.holdings):
            raise PlanningRefused("UNSUPPORTED_OPENING_EXIT", "Resume from full exits with a retained holding")
        for symbol, shares in plan.exits.items():
            holding = plan.holdings.get(symbol)
            if holding is None or shares != holding.shares or shares != prior.positions[symbol].shares:
                raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "The exit plan must cover each entire shadow holding")
        if isinstance(opened, dict) and opened.get("status") == "no_trade":
            raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "A no-trade receipt conflicts with the planned sell")
        if paper_coordinator_dsn is None:
            symbol = opening_symbols[0]
            require_reconciled_exit(connection, session, plan_id, symbol, plan.exits[symbol])
        else:
            require_paper_exits(connection, paper_coordinator_dsn, session, saved, account_id, plan.exits)
    else:
        if has_opening_intents(connection, session, plan_id, paper=paper):
            raise PlanningRefused("OPENING_NO_TRADE_REQUIRED", "Resolve opening orders before carrying the shadow state forward")
        if opened is None:
            raise PlanningRefused("OPENING_RESULT_MISSING", "The preceding plan needs a recorded opening outcome")
        if not isinstance(opened, dict) or opened.get("status") != "no_trade" or opened.get("target_session") != session.isoformat():
            raise PlanningRefused("OPENING_NO_TRADE_REQUIRED", "Carry-forward requires a no-trade opening for the preceding plan")
        if paper_coordinator_dsn is not None:
            paper_account = require_paper_account(account_id)
            if opened.get("paper_account_id") != str(paper_account) or opened.get("plan_request_id") != plan_id:
                raise PlanningRefused("PAPER_OPEN_RECEIPT_MISMATCH", "The opening receipt must match the PAPER plan and account")
            require_paper_approval(paper_coordinator_dsn, session, saved, paper_account, opened.get("plan_approval_id"))

    require_settled(prior)
    marked = prior.model_copy(update={
        "session": previous, "cash": plan.shadow_cash, "peak_nav": max(prior.peak_nav, plan.shadow_nav),
        "positions": {symbol: prior.positions[symbol].model_copy(update=holding.model_dump())
                      for symbol, holding in plan.holdings.items()},
    })
    return plan_id, marked, opening_symbols
