"""Opt-in Testudo shadow continuity. No account inputs or execution plans."""

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, Literal

from pydantic import model_validator

from . import testudo_band, testudo_stops, wealth_v3
from .planning import Contract, closing_calendar
from .v3_distributions import Conversion, Spin

if TYPE_CHECKING:
    from .rc1_backtest import Close

ORIGIN = date(2016, 1, 4)
CASH = Decimal("50000")


class Portfolio(Contract):
    """The queued adjustment and trailing floors travel with one shadow book."""

    profile: Literal["testudo/1"]
    book: wealth_v3.Book
    groups: tuple[testudo_stops.Group, ...]
    band: testudo_band.Band | None

    @model_validator(mode="after")
    def check(self):
        b = self.book
        cal = closing_calendar(b.session)
        if not cal.is_session(b.session) or len(b.history) != 4:
            raise ValueError("Testudo needs four prior rankings and an exchange session")
        if b.session < ORIGIN:
            if (b.session != cal.previous_session(ORIGIN).date() or b.cash != CASH or b.formation_started
                    or b.initialized or b.entries or self.groups or self.band):
                raise ValueError("invalid Testudo origin")
        members = [key for group in self.groups for key in group.members]
        eligible = {lot.security_id for lot in b.holdings if not lot.exit_reason}
        if len(members) != len(set(members)) or not set(members) <= eligible:
            raise ValueError("invalid carried Testudo groups")
        if self.band is not None and (self.elapsed < 126 or b.pending or b.entries or b.preference
                                      or any(h.exit_reason for h in b.holdings)
                                      or self.band.order != tuple(h.security_id for h in b.holdings)):
            raise ValueError("invalid carried Testudo rebalance")
        return self

    @property
    def elapsed(self) -> int:
        if self.book.session < ORIGIN:
            return -1
        return len(closing_calendar(ORIGIN).sessions_in_range(ORIGIN, self.book.session)) - 1

    @classmethod
    def seed(cls, prior: wealth_v3.Book) -> "Portfolio":
        if prior.session >= ORIGIN:
            raise ValueError("Testudo must start at the January 2016 epoch")
        return cls(profile="testudo/1", book=prior, groups=(), band=None)


@dataclass(frozen=True)
class Result:
    day: wealth_v3.Day
    portfolio: Portfolio
    hits: frozenset[str]


def _rebase(groups, prior, current, events):
    """Carry old basket price units through the same adjustments as each lot's entry."""
    changes = {e.security_id: e.delivered if isinstance(e, Conversion) else e.security_id
               for e in events if isinstance(e, (Spin, Conversion))}
    if not changes or not groups:
        return groups, ()
    by_slot = {lot.slot: lot for lot in current.holdings}
    scale = {}
    for old in prior.holdings:
        sid = old.security_id
        new = by_slot.get(old.slot)
        if sid in changes and new and new.security_id == changes[sid]:
            scale[sid] = (new.security_id, float(new.entry_signal / old.entry_signal))
    result, changed = [], []
    for group in groups:
        legs = {}
        for key, value, price in zip(group.members, group.values, group.prices, strict=True):
            sid, factor = scale.get(key, (key, 1.0))
            adjusted = price * factor
            if sid in legs:
                v, p = legs[sid]
                adjusted = (v + value) / (v / p + value / adjusted)
                value += v
            legs[sid] = value, adjusted
        if len(legs) > 1:
            members = tuple(sorted(legs))
            values, prices = zip(*(legs[k] for k in members), strict=True)
            dest = result if members == group.members else changed
            dest.append(testudo_stops.Group(members=members, floor=group.floor, values=values, prices=prices))
    return tuple(result), tuple(changed)


def advance(prior: Portfolio, market: wealth_v3.Market,
            histories: dict[str, tuple[float | None, ...]]) -> Result:
    """Advance one consecutive decision. The caller owns the dated, signal-price panel."""
    with localcontext() as ctx:
        ctx.prec = 64
        day = wealth_v3.advance(prior.book, market, band=prior.band)
        return _finish(prior, market, histories, day, prior.elapsed + 1)


def _finish(prior, market, histories, day, elapsed):
    """Apply shared stops and the band at the actual age of this book."""
    groups, changed = _rebase(prior.groups, prior.book, day.book, market.events)
    groups, hits = testudo_stops.update(groups, day, market, histories, changed=changed)
    if hits:
        lots = tuple(h.model_copy(update={"exit_reason": "stop"})
                     if h.security_id in hits and not h.exit_reason else h for h in day.book.holdings)
        day = replace(day, book=day.book.model_copy(update={"holdings": lots}))
    band = testudo_band.propose(day.book, market.securities, day.nav, elapsed)
    current = Portfolio(profile="testudo/1", book=day.book, groups=groups, band=band)
    return Result(day, current, hits)


@dataclass(frozen=True)
class Frame:
    close: "Close"
    portfolio: Portfolio
    hits: frozenset[str]


def tracks(inputs):
    """Never include pre-listing prices in the consecutive owned signal window."""
    from .rc1_signals import Start

    if isinstance(inputs, Start):
        return {}
    axis = tuple(closing_calendar(inputs.session).sessions_window(inputs.session, -64).date)
    if axis != inputs.dates[-64:] or axis[-1] != inputs.session:
        raise ValueError("misaligned group history")
    return {sid: tuple(p if d >= row.first else None for d, p in zip(axis, row.closes[-64:], strict=True))
            for sid, row in inputs.owned.items()}


def sessions(panel, *, plan=None, histories=None, restart=False):
    """Use the historical panel, event guards and original Sentinel. No simulator journal."""
    from . import rc1_backtest, rc1_event_history

    calendar = rc1_backtest._validate(panel, CASH)
    if panel.days[299] != ORIGIN:
        raise ValueError("Testudo requires the January 2016 decision origin")

    def market(panel, end, rows, book, state):
        return rc1_event_history.market(panel, end, rows, book, state, plan, histories=histories)

    yield from rc1_backtest._walk(panel, CASH, calendar, market, restart=restart, testudo_mode=True)
