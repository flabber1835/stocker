"""Build the first PAPER close's inputs from retained session windows."""

from datetime import date
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, StrictBool

from .planning import Contract, PlanningRefused, PriorState, adjacent_sessions, closing_calendar, require_settled
from .json_fields import unique_keys
from .ranking import MINIMUM_LEADERS, FrozenRanking, RankDay, RankHistory, durable_leadership
from .ranking_window import ScheduledWindow, certify_prices, compile_scheduled_ranking, price_axis, read_scheduled_window


class PaperBootstrap(Contract):
    schema_id: Literal["stocker.paper-bootstrap/1"] = Field(alias="schema")
    prior: PriorState
    window: ScheduledWindow
    portfolio_initialized: StrictBool | None = Field(default=None, exclude_if=lambda value: value is None)


def bootstrap_ranking(settings: PaperBootstrap) -> FrozenRanking:
    window, prior = settings.window, settings.prior
    calendar = closing_calendar(window.session)
    adjacent_sessions(calendar, window.session, prior.session)
    require_settled(prior)
    return compile_scheduled_ranking(window, None, set(prior.positions), calendar)


def prepare_bootstrap(session: date, starting_state: Path | None, directory: Path, *,
                      formation_started: bool = False, cash_usd: str | None = None,
                      portfolio_initialized: bool | None = None) -> PaperBootstrap:
    calendar = closing_calendar(session)
    previous, _ = adjacent_sessions(calendar, session)
    if (starting_state is None) == (cash_usd is None):
        raise PlanningRefused("PAPER_BOOTSTRAP_PRIOR_INVALID", "Supply either a starting-book file or a cash amount")
    if cash_usd is not None:
        if portfolio_initialized:
            raise PlanningRefused("PAPER_BOOTSTRAP_PRIOR_INVALID", "Use a starting-book file for an initialized portfolio")
        portfolio_initialized = False
    try:
        if starting_state is not None:
            prior = PriorState.model_validate(json.loads(starting_state.read_bytes(), object_pairs_hook=unique_keys))
        else:
            prior = PriorState(session=previous.isoformat(), cash=cash_usd, peak_nav=cash_usd, receivables="0",
                               controller_mode="full-risk-no-episode", pending_intents=(), positions={})
    except (OSError, ValueError, RecursionError):
        raise PlanningRefused("PAPER_BOOTSTRAP_PRIOR_INVALID", "Supply positive starting cash or a valid settled book") from None
    if prior.session != previous:
        raise PlanningRefused("SESSION_GAP", "Starting state must be from the previous exchange session")
    require_settled(prior)
    current = read_scheduled_window(directory / f"{session.isoformat()}.json", session)
    orders = []
    for day in price_axis(session, calendar)[-5:-1]:
        window = read_scheduled_window(directory / f"{day.isoformat()}.json", day)
        order = durable_leadership(certify_prices(window, price_axis(day, calendar)))
        orders.append(RankDay(session=day.isoformat(), order=order))
        formation_started = formation_started or len(order) >= MINIMUM_LEADERS
    seed = RankHistory(orders=tuple(orders), formation_started=formation_started)
    if current.seed is not None and current.seed != seed:
        raise PlanningRefused("PAPER_BOOTSTRAP_SEED_CONFLICT", "The existing seed differs from the retained price replay")
    current = current.model_copy(update={"seed": seed})
    compile_scheduled_ranking(current, None, set(prior.positions), calendar)
    return PaperBootstrap(schema="stocker.paper-bootstrap/1", prior=prior, window=current,
                          portfolio_initialized=portfolio_initialized)
