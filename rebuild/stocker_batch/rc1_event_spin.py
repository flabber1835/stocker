"""Apply a verified spin only to a held parent's historical opening and marks."""

from dataclasses import dataclass, replace
from datetime import date
from math import isfinite

from . import rc1_formation as formation, rc1_history, rc1_signals, v3_warmup
from .planning import PlanningRefused
from .v3_distributions import Spin
from .v3_entries import Quote


@dataclass(frozen=True)
class Plan:
    day: date
    parent: str
    fingerprints: tuple[str, ...]
    spins: tuple[Spin, ...]
    quotes: tuple[tuple[str, Quote], ...]


def _invalid():
    return PlanningRefused("RC1_SPIN_OWNERSHIP_UNPROVEN", "Review the prior book and parent price boundary")


def _pair(panel, rows, end, plan):
    """Two actual observations permit valuation but cannot form a listing window."""
    stock = panel.stocks[plan.parent]
    row = rows[plan.parent]
    before, today = stock.bars[end - 1:end + 1]
    prior, session = panel.days[end - 1:end + 1]
    for bar, day in ((before, prior), (today, session)):
        if not bar or bar.session != day or not all(
                x and x > 0 and isfinite(x) for x in (bar.volume, bar.raw_close, bar.signal_close)):
            raise _invalid()
    factor = (today.signal_close / float(today.raw_close)) / (before.signal_close / float(before.raw_close))
    if not isfinite(factor) or abs(factor - 1) > rc1_history.TOLERANCE:
        raise _invalid()
    if session == plan.day:
        (fp,) = plan.fingerprints
        if (panel.continuing.get((session, plan.parent)) != fp or any(row.bars)
                or [b for b in panel.boundaries[row.ticker] if b.session == session]
                != [rc1_history.Boundary(session, identity=fp)]):
            raise _invalid()
    elif (prior != plan.day or row.first != session or row.bars[-1] != today
          or any(b.session == session for b in panel.boundaries[row.ticker])):
        raise _invalid()
    return replace(row, first=prior, bars=(None,) * (len(row.bars) - 2) + (before, today))


def market(panel, end, rows, book, previous, plan: Plan | None, *, actions=None):
    """Caller supplies the verified plan, panel histories and immediately preceding state."""
    session = panel.days[end]
    prior = panel.days[end - 1]
    if book.session != prior or previous.session != prior:
        raise _invalid()
    if plan is None:
        return formation._market(panel, end, rows, book, actions=actions)
    key = plan.parent
    held = {h.security_id for h in book.holdings}
    pending = {e.security_id for e in book.entries}
    if session < plan.day or (session != plan.day and key not in held):
        return formation._market(panel, end, rows, book, actions=actions)
    if session == plan.day:
        spin, = plan.spins
        child, = plan.quotes
        if (key not in held or key in pending or spin.security_id != key or spin.child != child[0]
                or spin.child in held | pending | set(previous.prices) | panel.stocks.keys()
                or any(c.security_id == spin.child for c in book.claims)
                or any(r.notice.security_id == spin.child for r in book.pending)
                or panel.events.get((session, key))):
            raise _invalid()
    if session == plan.day or prior == plan.day:
        pair = _pair(panel, rows, end, plan)
        if key in previous.prices and previous.prices[key] != pair.bars[-2].signal_close:
            raise _invalid()
        original, _ = v3_warmup.ranking(rows, 299)
        market, window = formation._market(panel, end, rows | {key: pair}, book, actions=actions)
        if {k: v for k, v in market.securities.items() if v.signals is not None} != original:
            raise _invalid()
        if session == plan.day:
            market = market.model_copy(update=dict(events=(*market.events, spin),
                                                   quotes=market.quotes | dict(plan.quotes)))
        return market, window

    market, window = formation._market(panel, end, rows, book, actions=actions)
    # Keep the first post-distribution observation for held breadth only,
    # until it rolls out or another screening boundary intervenes.
    if plan.day in window.dates and rows[key].first == panel.days[panel.days.index(plan.day) + 1]:
        row = rows[key]
        start = panel.days.index(plan.day)
        offset = len(row.bars) - 1 - (end - start)
        bars = row.bars[:offset] + (panel.stocks[key].bars[start],) + row.bars[offset + 1:]
        history = replace(row, first=plan.day, bars=bars)
        window = rc1_signals.capture(market, panel.spy, rows | {key: history}, window.prices)
    return market, window
