"""Assemble an offline RC1 origin from a dated, frozen price panel."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from math import isfinite
from statistics import stdev
from uuid import UUID

from .planning import closing_calendar
from .ranking import MINIMUM_LEADERS, RankDay, RankedSecurity, durable_leadership
from .ranking_window import LOOKBACK, Listing, Observation, certified_signals
from .sentinel_planning import DatedSignals
from .v3_cycle import Seed
from .wealth_v3 import Book, Market


@dataclass(frozen=True)
class History:
    ticker: str
    issuer: str
    category: str
    first: date
    bars: tuple[Observation | None, ...]


@dataclass(frozen=True)
class Leaders:
    prices: dict[str, float]
    levels: tuple[float, ...]


def regime(spy: tuple[float, ...]) -> tuple[float, float]:
    if len(spy) < 21 or any(not isfinite(x) or x <= 0 for x in spy):
        raise ValueError("missing total-return SPY close")
    changes = [b / a - 1 for a, b in zip(spy[-21:-1], spy[-20:])]
    vol = stdev(changes)
    if not vol:
        raise ValueError("unavailable SPY volatility")
    return spy[-1] / spy[-21] - 1, stdev(changes[-5:]) / vol - 1


def ranking(histories: dict[str, History], index: int):
    eligible, prices = {}, {}
    for sid, row in histories.items():
        bar = row.bars[index]
        if not bar or not bar.signal_close:
            continue
        prices[sid] = bar.signal_close
        window = row.bars[index - LOOKBACK:index + 1]
        if None in window or row.first > window[0].session:
            continue
        terms = Listing(ticker=row.ticker, issuer_id=row.issuer, category=row.category,
                        first_session=str(row.first), bars=window)
        signals = certified_signals(terms)
        if signals:
            eligible[sid] = RankedSecurity(ticker=row.ticker, issuer_id=row.issuer,
                                           raw_close=bar.raw_close, signals=signals)
    if len(eligible) < MINIMUM_LEADERS:
        raise ValueError("insufficient ranked securities")
    return eligible, prices


def follow(previous: Leaders | None, ranked: dict[str, RankedSecurity], prices: dict[str, float]):
    levels = (1.0,)
    if previous:
        if not previous.prices.keys() <= prices.keys():
            raise ValueError("missing leadership mark")
        moves = [prices[sid] / old - 1 for sid, old in previous.prices.items()]
        levels = (*previous.levels[-40:], previous.levels[-1] * (1 + sum(moves) / len(moves)))
    count = max(MINIMUM_LEADERS, (len(ranked) + 9) // 10)
    order = sorted(ranked, key=lambda sid: (-ranked[sid].signals.recent, sid))
    return Leaders({sid: prices[sid] for sid in order[:count]}, levels)


def validate_panel(end: date, histories: dict[str, History]) -> tuple[date, ...]:
    sessions = tuple(closing_calendar(end).sessions_window(end, -300).date)
    if len(sessions) != 300 or sessions[-1] != end:
        raise ValueError("require 300 consecutive market sessions")
    if len({row.ticker for row in histories.values()}) != len(histories):
        raise ValueError("ambiguous ticker")
    for row in histories.values():
        if len(row.bars) != len(sessions) or any(
                b is not None and b.session != day for day, b in zip(sessions, row.bars)):
            raise ValueError("misaligned equity panel")
    return sessions


def warmup(end: date, spy: dict[date, float], histories: dict[str, History],
           cash: Decimal, *, account: UUID | None = None, native: bool = False, rank_at=None) -> tuple[Seed, Leaders]:
    """Return an input for the journal's existing historical origin."""
    sessions = validate_panel(end, histories)
    if set(spy) != set(sessions):
        raise ValueError("require 300 consecutive market sessions")
    benchmark = tuple(spy[d] for d in sessions)
    if native and any(not isfinite(p) or p <= 0 for p in benchmark):
        raise ValueError("missing total-return SPY close")
    history = []
    leaders = None
    for i in range(259, 300):
        ranked, prices = ranking(histories, i) if rank_at is None else rank_at(i, leaders)
        leaders = follow(leaders, ranked, prices)
        if 295 <= i < 299:
            history.append(RankDay(session=str(sessions[i]), order=durable_leadership(ranked)))
    levels = leaders.levels
    if native:
        from .rc1_signals import Start

        signals = Start(session=str(end), prices=leaders.prices, levels=levels, spy=benchmark[-21:])
    else:
        ret, ratio = regime(benchmark)
        signals = DatedSignals(session=str(end), damaged_breadth=0., green_breadth=0., stops20=0,
                               spy_r20=ret, spy_vol_ratio=ratio, shadow_r5=None, shadow_r10=None,
                               shadow_r20=None, shadow_r40=None, recent_r20=levels[-1] / levels[-21] - 1,
                               recent_r40=levels[-1] / levels[-41] - 1)
    prior = Book(session=sessions[-2], cash=cash, initialized=False, formation_started=False, history=tuple(history))
    seed = Seed(source="historical", action_account=account, checkpoint_id="origin", prior_peak=cash,
                prior=prior, market=Market(session=end, securities=ranked), signals=signals)
    return seed, leaders
