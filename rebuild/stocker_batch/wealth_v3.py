"""Advance the frozen, broker-free Wealth Core V3 model by one XNYS session."""

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field, StrictBool, model_validator

from .planning import Contract, adjacent_sessions, closing_calendar
from .ranking import MINIMUM_LEADERS, FrozenRanking, Name, RankDay, RankedSecurity
from .v3_actions import Action, Claim, Dividend, Settlement, settle
from .v3_distributions import Conversion, Spin
from .v3_choice import Cooldown, Preference, choose
from .v3_entries import Amount, Count, Entry, Holding, Quote, fill_entries
from .v3_ownership import observe, sell, tick
from .v3_pending import Notice, Release, Right

if TYPE_CHECKING:
    from .testudo_band import Band


def _check_notices(notices, paid):
    """Never represent one observation as two rights or as both pending and priced."""
    securities, assets, codes = set(), set(), set()
    sources = set(paid)
    for event in notices:
        for seen, key in ((securities, event.security_id), (assets, event.asset_id), (codes, event.cusip)):
            if (event.ex, key) in seen:
                raise ValueError("duplicate pending dividend group")
            seen.add((event.ex, key))
        for source in (event.digest(), *(str(row.provider_id) for row in event.sources)):
            if source in sources:
                raise ValueError("conflicting pending dividend source")
            sources.add(source)


class Book(Contract):
    version: Literal["stocker.wealth-core-v3/1", "stocker.wealth-core-v3/2"] = "stocker.wealth-core-v3/1"
    session: date
    cash: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
    formation_started: StrictBool
    initialized: StrictBool
    holdings: tuple[Holding, ...] = ()
    entries: tuple[Entry, ...] = ()
    claims: tuple[Claim, ...] = ()
    cooling: tuple[Cooldown, ...] = ()
    preference: Preference | None = None
    history: Annotated[tuple[RankDay, ...], Field(max_length=4)] = ()
    pending: tuple[Right, ...] = Field(default=(), exclude_if=lambda rights: not rights)

    @model_validator(mode="after")
    def check_book(self):
        occupied = (*self.holdings, *self.entries, *self.cooling)
        if len({item.slot for item in occupied}) != len(occupied):
            raise ValueError("slot is occupied more than once")
        if (self.initialized or self.entries) and not self.formation_started:
            raise ValueError("missing formation flag")
        if not self.initialized and (self.holdings or self.claims or self.cooling or self.preference):
            raise ValueError("unused book cannot contain ownership history")
        if self.pending:
            if (not self.initialized or self.version != "stocker.wealth-core-v3/2"
                    or any(r.notice.ex > self.session for r in self.pending)):
                raise ValueError("pending rights require an initialized, dated version 2 book")
            _check_notices((r.notice for r in self.pending), (c.source for c in self.claims))
        if (self.initialized and len(self.entries) > 1) or (self.preference and self.entries):
            raise ValueError("multiple post-formation choices")
        if self.entries:
            blocked = {h.security_id for h in (*self.holdings, *self.cooling)}
            issuers = {h.issuer_id for h in self.holdings}
            for entry in self.entries:
                if entry.security_id in blocked or entry.issuer_id in issuers:
                    raise ValueError("ineligible pending admission")
                blocked.add(entry.security_id)
                issuers.add(entry.issuer_id)
        return self


class Miss(Contract):
    """Research fault injected into one modeled opening only."""
    security_id: Name
    skip_closes: Count = 0


class Market(Contract):
    session: date
    securities: dict[Name, RankedSecurity]
    quotes: dict[Name, Quote] = Field(default_factory=dict)
    signals: dict[Name, Amount | None] = Field(default_factory=dict)
    unavailable: tuple[Name, ...] = ()
    events: tuple[Action, ...] = ()
    miss: Miss | None = None


@dataclass(frozen=True)
class Day:
    book: Book
    nav: Decimal
    sold: tuple[Holding, ...]
    bought: tuple[Holding, ...]
    cancelled: tuple[Entry, ...]


def advance(prior: Book, market: Market, *, band: "Band | None" = None) -> Day:
    calendar = closing_calendar(market.session)
    adjacent_sessions(calendar, market.session, prior.session)
    if prior.history:
        axis = calendar.sessions_window(prior.session, -len(prior.history))
        if [d.session for d in prior.history] != [day.date().isoformat() for day in axis]:
            raise ValueError("rank history must end with consecutive decisions through the prior close")
    with localcontext() as ctx:
        ctx.prec = 64
        return _advance(prior, market, band=band)


def _rebind(prior: Book, market: Market, settled: Settlement):
    """Session-effective identities are known before fills. Ignore closing prices here."""
    for event in market.events:
        if isinstance(event, Conversion):
            row = market.securities.get(event.delivered)
            if row and row.issuer_id != event.issuer_id:
                raise ValueError("conversion conflicts with delivered issuer")
    held = []
    issuers = {}
    for lot in settled.holdings:
        row = market.securities.get(lot.security_id)
        if row and row.issuer_id != lot.issuer_id:
            lot = lot.model_copy(update={"issuer_id": row.issuer_id})
        if issuers.setdefault(lot.issuer_id, lot.security_id) != lot.security_id:
            raise ValueError("distinct holdings now share an issuer")
        held.append(lot)
    blocked = set(settled.terminal).union(market.unavailable, issuers.values())
    entries = []
    for entry in sorted(prior.entries, key=lambda item: item.slot):
        if entry.security_id in blocked:
            continue
        row = market.securities.get(entry.security_id)
        issuer = row.issuer_id if row else entry.issuer_id
        if issuer not in issuers:
            issuers[issuer] = entry.security_id
            entries.append(entry if issuer == entry.issuer_id else entry.model_copy(update={"issuer_id": issuer}))
    return tuple(held), tuple(entries)


def _distributions(prior: Book, market: Market) -> tuple[Settlement, tuple[Right, ...]]:
    """Record ownership before fills. Only already verified releases can add closing claims."""
    notices = [e for e in market.events if isinstance(e, Notice)]
    releases = [e for e in market.events if isinstance(e, Release)]
    if not (prior.pending or notices or releases):
        return settle(prior.holdings, prior.claims, market.events, market.quotes), ()

    actions = tuple(e for e in market.events if not isinstance(e, (Notice, Release)))
    conflicts = {e.security_id for e in actions}
    conflicts.update(e.child for e in actions if isinstance(e, Spin))
    conflicts.update(e.delivered for e in actions if isinstance(e, Conversion))
    if any(n.ex != market.session or n.security_id in conflicts for n in notices):
        raise ValueError("pending dividend needs an isolated ex-date")
    paid = {c.source for c in prior.claims} | {e.source for e in actions if isinstance(e, Dividend)}
    _check_notices([*(r.notice for r in prior.pending), *notices], paid)

    rights = {(r.notice.ex, r.notice.security_id): r for r in prior.pending}
    claims = []
    for event in sorted(releases, key=lambda e: (e.ex, e.security_id)):
        right = rights.pop((event.ex, event.security_id), None)
        if (right is None or event.known >= market.session or not right.notice.confirmed_price
                or event.origin != right.notice.digest() or event.per_share != right.notice.total()):
            raise ValueError("unverified or repeated dividend release")
        claims.append(Claim(kind="dividend", security_id=event.security_id, source=event.origin,
                            remaining=1, amount=right.shares * event.per_share))
    for notice in notices:
        shares = sum(lot.shares for lot in prior.holdings if lot.security_id == notice.security_id)
        if shares:
            rights[notice.ex, notice.security_id] = Right(notice=notice, shares=shares)
    # New releases never participate in settlement at this opening.
    settled = settle(prior.holdings, prior.claims, actions, market.quotes)
    return replace(settled, claims=(*settled.claims, *claims)), tuple(rights[k] for k in sorted(rights))


def _advance(prior: Book, market: Market, *, band: "Band | None" = None) -> Day:
    if set(market.unavailable).intersection(market.quotes):
        raise ValueError("an unavailable opening cannot provide an executable quote")
    settled, pending = _distributions(prior, market)
    return _from_settlement(prior, market, settled, pending, band)


def _from_settlement(prior, market, settled, pending, band):
    """Keep the same purchases, exits, ranking and sizing after a dated settlement."""
    positions, entries = _rebind(prior, market, settled)
    held, sold, proceeds = sell(positions, market.quotes, market.unavailable)
    released = (*settled.released, *((h.slot, h.security_id) for h in sold))
    cooling = tick(prior.cooling, released)
    cash = prior.cash + settled.open_credit + proceeds
    preference = prior.preference
    if market.miss:
        if not prior.initialized or len(entries) != 1 or entries[0].security_id != market.miss.security_id:
            raise ValueError("a modeled miss requires one matching post-formation opening")
        preference = Preference(security_id=market.miss.security_id, reason="miss", wait=market.miss.skip_closes)
        entries = ()
    cash, bought = fill_entries(cash, entries, market.quotes)
    if band is not None and not sold and not bought and not prior.entries:
        held, dust = band.execute(held, market.quotes, settled)
        cash += dust
    new_slots = {h.slot for h in bought}
    cancelled = tuple(e for e in prior.entries if e.slot not in new_slots)
    holdings = tuple(sorted((*held, *bought), key=lambda h: h.slot))
    cash += settled.close_credit
    nav = cash + sum(c.amount for c in settled.claims)
    for lot in holdings:
        row = market.securities.get(lot.security_id)
        if row is None or row.raw_close is None or row.issuer_id != lot.issuer_id:
            raise ValueError("holding requires matching current identity and closing valuation")
        if lot.security_id not in market.signals or (market.signals[lot.security_id] is None and row.signals):
            raise ValueError("missing owned signal close or inconsistent ranked evidence")
        nav += lot.shares * row.raw_close

    ranking = FrozenRanking(schema="stocker.v5-ranking/1", session=market.session.isoformat(),
                            previous=prior.history, formation_started=prior.formation_started,
                            securities=market.securities, held_issuers={})
    initialized = prior.initialized or bool(bought)
    choice = choose(ranking, initialized=initialized, cash=cash, nav=nav, occupied=holdings,
                    claims=settled.claims, cooling=cooling, terminal=settled.terminal, preference=preference)
    leaders = set(choice.rank.order)
    marked = []
    for lot in holdings:
        sid = lot.security_id
        qualified = sid in leaders and market.securities[sid].signals.recent >= 0
        marked.append(observe(lot, market.signals[sid], qualified=qualified, entered=lot.slot in new_slots))
    book = Book(version="stocker.wealth-core-v3/2" if pending else prior.version, pending=pending,
                session=market.session, cash=cash, holdings=tuple(marked), claims=settled.claims,
                cooling=cooling, entries=choice.entries, preference=choice.preference,
                initialized=initialized, formation_started=prior.formation_started or len(leaders) >= MINIMUM_LEADERS,
                history=(*prior.history[-3:], choice.rank))
    return Day(book, nav, sold, bought, cancelled)
