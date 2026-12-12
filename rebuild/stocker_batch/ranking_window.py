"""Compile one Median-5 ranking from point-in-time prices and identity data."""

from math import isfinite, log, log1p, sqrt
from typing import Annotated, Literal

from pydantic import Field, StrictBool

from .planning import PlanningRefused, Positive, Session, closing_calendar
from .ranking import CertifiedSignals, Finite, FrozenInput, FrozenRanking, Name, RankDay, RankedSecurity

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


class RankingWindow(FrozenInput):
    schema_id: Literal["stocker.v5-ranking-window/1"] = Field(alias="schema")
    session: Session
    formation_started: StrictBool
    previous: Annotated[tuple[RankDay, ...], Field(min_length=4, max_length=4)]
    held_issuers: dict[Name, Name]
    securities: dict[Name, Listing]


def certified_signals(listing: Listing) -> CertifiedSignals | None:
    category = listing.category or ""
    if ("Common Stock" not in category or "Warrant" in category or "Preferred" in category
            or len(listing.bars) != LOOKBACK + 1):
        return None
    signal_day = listing.bars[-1]
    if (listing.first_session is None or listing.first_session > signal_day.session
            or (listing.last_session is not None and listing.last_session < signal_day.session)
            or signal_day.raw_close < 1):
        return None

    liquidity_bars = listing.bars[-LIQUIDITY_SESSIONS:]
    if any(bar.volume is None for bar in liquidity_bars):
        return None
    dollars = [float(bar.raw_close) * bar.volume for bar in liquidity_bars]
    if (not all(isfinite(value) for value in dollars) or dollars[-1] < 5_000_000
            or sum(dollars) / LIQUIDITY_SESSIONS < 20_000_000):
        return None

    closes = [bar.signal_close for bar in listing.bars]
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
    calendar = closing_calendar(window.session)
    try:
        axis = calendar.sessions_window(window.session, -(LOOKBACK + 1)).date.tolist()
    except ValueError:
        raise PlanningRefused("RANKING_WINDOW_SESSION", "Use a close with 126 preceding XNYS sessions") from None
    rank_days = [day.isoformat() for day in axis[-5:-1]]
    if [day.session for day in window.previous] != rank_days:
        raise PlanningRefused("RANKING_WINDOW_HISTORY", "Supply the leadership orders for the four prior XNYS sessions")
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
    marked = {row.ticker for row in securities.values()}
    if not window.held_issuers.keys() <= marked:
        raise PlanningRefused("RANKING_WINDOW_MARKS", "Supply a current raw close for each holding")
    return FrozenRanking(
        schema="stocker.v5-ranking/1", session=window.session.isoformat(), formation_started=window.formation_started,
        previous=window.previous, held_issuers=window.held_issuers, securities=securities,
    )
