"""Resume the shadow portfolio using a committed simulated no-trade opening."""

from datetime import date

from .execution import ACCOUNT_LOCK, INTENTS, PREFLIGHT, OpeningPlan
from .planning import (
    ALPACA_CLOSE_SOURCE, VERSION, Amount, CloseInput, MarkedPosition, NetAssetValue,
    PlanningRefused, PriorState, SecurityID, Session, require_settled,
)
from .postgres import TABLE


class SavedShadow(OpeningPlan):
    close_session: Session
    shadow_cash: Amount
    shadow_nav: NetAssetValue
    holdings: dict[SecurityID, MarkedPosition]


def resume_no_trade(connection, session: date, previous: date) -> tuple[str, PriorState]:
    # Keep the opening journal stable through publication of the next plan.
    connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", ACCOUNT_LOCK)
    row = connection.execute(f"""
        SELECT closed.request_id, closed.frozen_input, closed.result, opened.result,
               EXISTS (
                   SELECT 1 FROM {INTENTS} AS intent
                   WHERE intent.kind = 'opening' AND (
                       intent.plan_request_id = closed.request_id OR
                       (intent.result->>'status' = 'unknown' AND intent.result->>'target_session' <= %s)
                   )
               )
        FROM {TABLE} AS closed
        LEFT JOIN {PREFLIGHT} AS opened
            ON opened.target_session = closed.target_session AND opened.plan_request_id = closed.request_id
        WHERE closed.target_session = %s
    """, (session.isoformat(), session)).fetchone()
    if row is None:
        raise PlanningRefused("PRIOR_CLOSE_MISSING", "The immediately preceding close has no saved plan")
    plan_id, frozen, saved, opened, outstanding = row
    if outstanding:
        raise PlanningRefused("OPENING_NO_TRADE_REQUIRED", "Resolve opening orders before carrying the shadow state forward")
    if opened is None:
        raise PlanningRefused("OPENING_RESULT_MISSING", "The preceding plan needs a recorded opening outcome")
    if not isinstance(opened, dict) or opened.get("status") != "no_trade" or opened.get("target_session") != session.isoformat():
        raise PlanningRefused("OPENING_NO_TRADE_REQUIRED", "Carry-forward requires a no-trade opening for the preceding plan")

    try:
        if (not isinstance(saved, dict) or saved.get("status") != "planned" or saved.get("planner_version") != VERSION
                or saved.get("request_id") != plan_id):
            raise ValueError("Invalid preceding result")
        source = CloseInput.model_validate(frozen)
        plan = SavedShadow.model_validate(saved.get("plan"))
        if (source.snapshot.source != ALPACA_CLOSE_SOURCE or source.snapshot.session != previous
                or plan.close_session != previous or plan.target_session != session
                or plan.exits or plan.buys or plan.holdings.keys() != source.prior.positions.keys()):
            raise ValueError("Incompatible preceding plan")
    except ValueError:
        raise PlanningRefused("PRIOR_CLOSE_INVALID", "The preceding plan is not an eligible Alpaca shadow close") from None

    prior = source.prior
    require_settled(prior)
    return plan_id, prior.model_copy(update={
        "session": previous, "cash": plan.shadow_cash, "peak_nav": max(prior.peak_nav, plan.shadow_nav),
        "positions": {symbol: prior.positions[symbol].model_copy(update=holding.model_dump())
                      for symbol, holding in plan.holdings.items()},
    })
