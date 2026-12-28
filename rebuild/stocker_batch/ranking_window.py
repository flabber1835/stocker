"""Compile one Median-5 ranking from point-in-time prices and identity data."""

from datetime import date
import json
from math import isfinite, log, log1p, sqrt
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StrictBool

from .planning import PlanningRefused, Positive, Session, closing_calendar
from .json_fields import unique_keys
from .ranking import CertifiedSignals, Finite, FrozenInput, FrozenRanking, Name, RankDay, RankHistory, RankedSecurity

LOOKBACK = 126
RECENT = 21
LIQUIDITY_SESSIONS = 20
ANNUALIZATION = sqrt(252)


class Observation(FrozenInput):
    session: Session
    raw_close: Positive
    signal_close: Annotated[Finite, Field(gt=0)] | None
    volume: Annotated[Finite, Field(ge=0)] | None


class Listing(FrozenInput):
    ticker: Name
    issuer_id: Name
    category: Name | None
    first_session: Session | None
    last_session: Session | None = None
    cooling_down: StrictBool = False
    bars: Annotated[tuple[Observation, ...], Field(max_length=LOOKBACK + 1)]


class PriceWindow(FrozenInput):
    session: Session
    securities: dict[Name, Listing]


class RankingWindow(PriceWindow):
    schema_id: Literal["stocker.v5-ranking-window/1"] = Field(alias="schema")
    formation_started: StrictBool
    previous: Annotated[tuple[RankDay, ...], Field(min_length=4, max_length=4)]
    held_issuers: dict[Name, Name]


class ScheduledWindow(PriceWindow):
    schema_id: Literal["stocker.paper-price-window/1"] = Field(alias="schema")
    seed: RankHistory | None = None


def certified_signals(listing: Listing) -> CertifiedSignals | None:
    category = listing.category or ""
    if ("Common Stock" not in category or "Warrant" in category or "Preferred" in category
            or len(listing.bars) != LOOKBACK + 1):
        return None
    signal_day = listing.bars[-1]
    if (listing.first_session is None or listing.first_session > listing.bars[0].session
            or (listing.last_session is not None and listing.last_session < signal_day.session)
            or signal_day.raw_close < 1):
        return None

    liquidity_bars = listing.bars[-LIQUIDITY_SESSIONS:]
    if any(bar.volume is None for bar in liquidity_bars):
        return None
    dollars = [float(bar.raw_close) * bar.volume for bar in liquidity_bars]
    return _signals_from_prices([bar.signal_close for bar in listing.bars], dollars)


def _signals_from_prices(closes, dollars):
    """Pure arithmetic after listing qualification and raw liquidity measurement."""
    if len(closes) != LOOKBACK + 1 or len(dollars) != LIQUIDITY_SESSIONS:
        raise ValueError("incomplete ranking inputs")
    if (not all(isfinite(value) for value in dollars) or dollars[-1] < 5_000_000
            or sum(dollars) / LIQUIDITY_SESSIONS < 20_000_000):
        return None

    if None in closes:
        return None
    formation = closes[:-RECENT]
    momentum = formation[-1] / formation[0] - 1.0
    recent = closes[-1] / formation[-1] - 1.0
    if not isfinite(momentum) or not isfinite(recent) or momentum <= -1.0:
        return None
    try:
        returns = [log(close / previous) for previous, close in zip(formation, formation[1:])]
    except ValueError:
        return None
    mean = sum(returns) / len(returns)
    variance = sum((value - mean) ** 2 for value in returns) / (len(returns) - 1)
    if not isfinite(variance) or variance <= 0:
        return None
    volatility = sqrt(variance) * ANNUALIZATION
    return CertifiedSignals(momentum=momentum, recent=recent, volatility=volatility, score=log1p(momentum) / volatility)


def compile_ranking(window: RankingWindow) -> FrozenRanking:
    history = RankHistory(formation_started=window.formation_started, orders=window.previous)
    calendar = closing_calendar(window.session)
    return compile_window(window, history, set(window.held_issuers), calendar, held_issuers=window.held_issuers)


def price_axis(session: date, calendar) -> list[date]:
    try:
        return calendar.sessions_window(session, -(LOOKBACK + 1)).date.tolist()
    except ValueError:
        raise PlanningRefused("RANKING_WINDOW_SESSION", "Use a close with 126 preceding XNYS sessions") from None


def certify_prices(window: PriceWindow, axis: list[date]) -> dict[str, RankedSecurity]:
    valid_dates = set(axis)

    securities = {}
    for sid, listing in window.securities.items():
        dates = [bar.session for bar in listing.bars]
        if dates != sorted(set(dates)) or not valid_dates.issuperset(dates):
            raise PlanningRefused("RANKING_WINDOW_BARS", "Bars must be unique and ordered within the 127-session window")
        if not dates or dates[-1] != window.session:
            continue
        securities[sid] = RankedSecurity(
            ticker=listing.ticker, issuer_id=listing.issuer_id,
            raw_close=listing.bars[-1].raw_close, signals=certified_signals(listing),
            cooling_down=listing.cooling_down,
        )
    if len({row.ticker for row in securities.values()}) != len(securities):
        raise PlanningRefused("PAPER_RANKING_UNIVERSE_INVALID", "Use unique tickers for current listings in each price window")
    return securities


def compile_window(window: PriceWindow, history: RankHistory, held: set[str], calendar,
                   *, held_issuers: dict[str, str] | None = None) -> FrozenRanking:
    axis = price_axis(window.session, calendar)
    rank_days = [day.isoformat() for day in axis[-5:-1]]
    if [day.session for day in history.orders] != rank_days:
        raise PlanningRefused("RANKING_WINDOW_HISTORY", "Supply the leadership orders for the four prior XNYS sessions")
    securities = certify_prices(window, axis)
    marked = {row.ticker: row.issuer_id for row in securities.values()}
    if not held <= marked.keys():
        raise PlanningRefused("RANKING_WINDOW_MARKS", "Supply a current raw close for each holding")
    return FrozenRanking(
        schema="stocker.v5-ranking/1", session=window.session.isoformat(), formation_started=history.formation_started,
        previous=history.orders, held_issuers=held_issuers if held_issuers is not None else {ticker: marked[ticker] for ticker in held},
        securities=securities,
    )


def read_scheduled_window(path: Path, session: date) -> ScheduledWindow:
    try:
        payload = path.read_bytes()
    except FileNotFoundError:
        raise PlanningRefused("PAPER_RANKING_WINDOW_MISSING", "The dated price window has not been published") from None
    except OSError:
        raise PlanningRefused("PAPER_RANKING_WINDOW_UNREADABLE", "Read the dated price window for this PAPER close") from None
    try:
        window = ScheduledWindow.model_validate(json.loads(payload, object_pairs_hook=unique_keys))
    except (ValueError, RecursionError):
        raise PlanningRefused("PAPER_RANKING_WINDOW_INVALID", "Use a valid dated PAPER price window") from None
    if window.session != session:
        raise PlanningRefused("PAPER_RANKING_SESSION_MISMATCH", "The price window must describe the completed session")
    return window


def compile_scheduled_ranking(window: ScheduledWindow, history: RankHistory | None, held: set[str], calendar) -> FrozenRanking:
    if history is not None and window.seed is not None and window.seed != history:
        raise PlanningRefused("PAPER_RANKING_HISTORY_CONFLICT", "The published rank history must carry into this close")
    history = history if history is not None else window.seed
    if history is None:
        raise PlanningRefused("PAPER_RANKING_HISTORY_MISSING", "Seed the first ranked close with the four preceding orders")
    return compile_window(window, history, held, calendar)


def load_scheduled_ranking(directory: Path, session: date, history: RankHistory | None, held: set[str], calendar) -> FrozenRanking:
    window = read_scheduled_window(directory / f"{session.isoformat()}.json", session)
    return compile_scheduled_ranking(window, history, held, calendar)
