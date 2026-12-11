"""Load the previous shadow book and verify the opening journal."""

from datetime import date
from decimal import Decimal
import os
from uuid import UUID

from . import paper_coordination as coordination
from .alpaca_paper import PAPER_BINDINGS, parse_nonzero_uuid
from .execution import (
    ACCOUNT_LOCK, INTENTS, PAPER_ACCOUNT, PAPER_INITIALIZED_SQL, PREFLIGHT, OpeningPlan, full_exit_matches, has_opening_intents,
    require_close_mode, require_reconciled_exit,
)
from .paper_orders import TERMINAL_WITHOUT_FULL_FILL
from .paper_sell import exit_order_id, planned_exit_key
from .planning import (
    ALPACA_CLOSE_SOURCE, VERSION, CloseInput, MarkedPosition, NetAssetValue,
    PlanningRefused, PriorState, SecurityID, Session, ShadowCash, require_settled, shadow_cash_after_sale,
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
                           *, order_id: str | None = None) -> None:
    if not isinstance(approval_id, str):
        raise PlanningRefused("PAPER_OPEN_RECEIPT_MISMATCH", "The opening receipt must name the PAPER approval")
    try:
        with coordination.connect(dsn) as coordinator:
            approval = coordination.find_approval(coordinator, approval_id)
            if approval is None or not coordination.approval_matches(approval, saved, account_id, session):
                raise PlanningRefused("PAPER_PLAN_APPROVAL_MISMATCH", "The opening receipt must pin the exact approved PAPER plan")
            if order_id is not None and not coordination.has_claim(coordinator, order_id, approval_id):
                raise PlanningRefused("PAPER_EXIT_CLAIM_MISSING", "The original PAPER sell must have a claim for this approval")
    except coordination.CoordinationUnavailable:
        raise PlanningRefused("PAPER_COORDINATOR_UNAVAILABLE", "The PAPER approval could not be verified") from None


def require_paper_exit(connection, dsn: str, session: date, saved: dict, bound_account: UUID | None,
                       symbol: str, shares: Decimal) -> None:
    plan_id = saved["request_id"]
    row = connection.execute(f"""
        SELECT client_order_id, result FROM {INTENTS} WHERE plan_request_id = %s AND kind = 'paper_exit'
          AND previous_order_id IS NULL AND security_id = %s AND shares = %s AND notional IS NULL
    """, (plan_id, symbol, shares)).fetchone()
    if row is None:
        raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "The opening requires the original approved PAPER sell")
    account_id = require_paper_account(bound_account)
    order_id = exit_order_id(planned_exit_key(account_id, session))
    stored_id, result = row
    valid = stored_id == order_id and full_exit_matches(result, session, plan_id, order_id, symbol, shares)
    broker_status = result.get("broker_status") if valid else None
    if (not isinstance(broker_status, str) or broker_status not in TERMINAL_WITHOUT_FULL_FILL | {"filled"}
            or parse_nonzero_uuid(result.get("broker_order_id")) is None):
        raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "The original PAPER sell must be fully reconciled with a zero position")
    if has_opening_intents(connection, session, plan_id, paper=True, except_order_id=order_id):
        raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "Resolve the other opening orders before resuming the close")
    require_paper_approval(dsn, session, saved, account_id, result.get("plan_approval_id"), order_id=order_id)


def resume_close(
    connection, session: date, previous: date, *, paper_coordinator_dsn: str | None = None,
) -> tuple[str, PriorState, str | None]:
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
        expected_holdings = source.prior.positions.keys()
        if source.opening_exit is not None:
            expected_holdings = expected_holdings - {source.opening_exit.security_id}
        if (source.snapshot.source != ALPACA_CLOSE_SOURCE or source.snapshot.session != previous
                or plan.close_session != previous or plan.target_session != session
                or plan.buys or plan.holdings.keys() != expected_holdings):
            raise ValueError("Incompatible preceding plan")
    except ValueError:
        raise PlanningRefused("PRIOR_CLOSE_INVALID", "The preceding plan is not an eligible Alpaca shadow close") from None

    if alpaca_capture_id(frozen) != plan_id:
        raise PlanningRefused("PRIOR_CLOSE_FINGERPRINT_MISMATCH", "The frozen input differs from the preceding plan's capture ID")

    prior = source.prior
    if (opening_exit := source.opening_exit) is not None:
        sold = prior.positions.get(opening_exit.security_id)
        if sold is None or plan.shadow_cash != shadow_cash_after_sale(prior.cash, sold.shares, opening_exit.raw_open):
            raise PlanningRefused("PRIOR_CLOSE_CASH_MISMATCH", "Saved shadow cash must include the frozen sale proceeds exactly once")

    opening_symbol = None
    if plan.exits:
        if len(plan.exits) != 1 or len(plan.holdings) < 2:
            raise PlanningRefused("UNSUPPORTED_OPENING_EXIT", "Resume from one full exit with a retained holding")
        opening_symbol, shares = next(iter(plan.exits.items()))
        holding = plan.holdings.get(opening_symbol)
        if holding is None or shares != holding.shares or shares != source.prior.positions[opening_symbol].shares:
            raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "The exit plan must cover the entire shadow holding")
        if isinstance(opened, dict) and opened.get("status") == "no_trade":
            raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "A no-trade receipt conflicts with the planned sell")
        if paper_coordinator_dsn is None:
            require_reconciled_exit(connection, session, plan_id, opening_symbol, shares)
        else:
            require_paper_exit(connection, paper_coordinator_dsn, session, saved, account_id, opening_symbol, shares)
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
    return plan_id, marked, opening_symbol
