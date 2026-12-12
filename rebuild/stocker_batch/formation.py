"""Plan the first Wealth Core formation cohort without broker access."""

from decimal import Decimal

from .paper_bootstrap import PaperBootstrap, bootstrap_ranking
from .planning import V5_SLOTS, PlanningRefused, adjacent_sessions, closing_calendar, decimal_text, intended_admission
from .ranking import select_candidates


def plan_initial_formation(prepared: PaperBootstrap) -> dict:
    prior = prepared.prior
    if prior.positions or prior.pending_dividends or prior.receivables or prior.peak_nav != prior.cash:
        raise PlanningRefused("FORMATION_PRIOR_INVALID", "Initial formation requires a fresh cash-only shadow book")

    frame = bootstrap_ranking(prepared)
    cash = prior.cash

    def affordable(raw_close: Decimal) -> bool:
        return intended_admission(cash, cash, raw_close) is not None

    decision = select_candidates(frame, limit=V5_SLOTS, affordable=affordable)
    entries = []
    if decision.selected:
        first = frame.securities[decision.selected[0]]
        intended = decimal_text(intended_admission(cash, cash, first.raw_close))
        entries = [{"slot_id": slot, "security_id": sid, "ticker": frame.securities[sid].ticker,
                    "intended_dollars": intended}
                   for slot, sid in enumerate(decision.selected)]

    session = prepared.window.session
    _, target = adjacent_sessions(closing_calendar(session), session)
    return {"schema": "stocker.initial-formation-plan/1", "close_session": frame.session,
            "target_session": target.isoformat(), "shadow_cash": decimal_text(cash), "entries": entries}
