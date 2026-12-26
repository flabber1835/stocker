"""Map a verified dated RC1 panel into the accepted research book's price and identity domains."""

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
from hashlib import sha256
from math import isclose
from pathlib import Path
from typing import Annotated
from uuid import UUID

from pydantic import ConfigDict, Field

from . import rc1_actions, rc1_collect, rc1_daily, rc1_event_parser, rc1_panel, rc1_prices
from . import testudo_daily, v3_actions
from .alpaca_data import action_window
from .figi import Identity
from .planning import Contract, PlanningRefused, session_input
from .postgres import canonical_json
from .ranking import Name
from .rc1_event_terms import Listing

Amount = Annotated[Decimal, Field(gt=0, strict=True, allow_inf_nan=False)]
Figi = Annotated[str, Field(pattern=r"^[A-Z0-9]{12}$")]
Cusip = Annotated[str, Field(pattern=r"^[A-Z0-9@#*]{9}$")]


class Announcement(Contract):
    event: UUID
    due: date
    processed: date
    fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Link(Contract):
    model_config = ConfigDict(revalidate_instances="always")
    asset: Identity
    security_id: Name
    issuer_id: Name
    signal_scale: Amount = Decimal(1)
    previous_signal: Amount | None = None
    cusip: Cusip | None = None
    watch: tuple[Announcement, ...] = Field(default=(), exclude_if=lambda value: not value)
    outstanding: tuple[Announcement, ...] = Field(default=(), exclude_if=lambda value: not value)
    figi: tuple[Figi, Figi] | None = Field(default=None, exclude_if=lambda value: value is None)
    review: tuple[date, Name, str] | None = Field(default=None, exclude_if=lambda value: value is None)
    review_b64: str | None = Field(default=None, repr=False, exclude_if=lambda value: value is None)
    near_ranking: bool = Field(default=False, exclude_if=lambda value: not value)


def link_digest(links: dict[UUID, Link]) -> str:
    return sha256(canonical_json({str(k): v.model_dump(mode="json") for k, v in links.items()})).hexdigest()


def _invalid():
    return PlanningRefused("TESTUDO_COLLECTION_CONFLICT", "Verify the dated listing, terms and prior signal basis")


def _scaled(value, link):
    return None if value is None else float(Decimal(str(value)) * link.signal_scale)


def _bridge(prior, panel, links, pinned):
    day = prior.decision.next_open
    book = prior.portfolio.book
    if (not panel.catalog or panel.catalog.session != day or panel.prices.sessions[-1:] != (day,)
            or panel.catalog.missing or book.pending or link_digest(links) != pinned
            or links.keys() != panel.series.keys()
            or links.keys() != {k for k, e in panel.catalog.entries.items() if e.decision.status == "eligible"}):
        raise _invalid()
    by_id, native = {}, {}
    for key, value in links.items():
        link = Link.model_validate(value)
        row = panel.series[key]
        stable = str(row.permanent_id or key)
        if (key != link.asset.asset_id or not key.int or row.asset != link.asset or row.valid_through != day
                or panel.catalog.entries[key].asset != link.asset
                or link.security_id in by_id or stable in native or len(row.bars) != 300):
            raise _invalid()
        by_id[link.security_id] = stable
        native[stable] = link
    held = {}
    expected = prior.signals.prices.copy()
    for lot in (*book.holdings, *book.entries):
        key = by_id.get(lot.security_id)
        if key is None or native[key].issuer_id != lot.issuer_id:
            raise _invalid()
        link = native[key]
        held[key] = link.asset.ticker
        if lot.security_id not in expected:
            if link.previous_signal is None:
                raise _invalid()
            expected[lot.security_id] = float(link.previous_signal)
    for sid, old in expected.items():
        if sid not in by_id:
            raise _invalid()
        link = native[by_id[sid]]
        row = panel.series[link.asset.asset_id]
        previous, current = row.bars[-2:]
        if (row.valid_from > book.session or not previous or not previous.signal_close
                or not current or not current.volume or not current.signal_close
                or not isclose(_scaled(previous.signal_close, link), old, rel_tol=1e-12)
                or link.previous_signal is not None and not isclose(float(link.previous_signal), old, rel_tol=1e-12)):
            raise _invalid()
    return held, native


def capture(prior: testudo_daily.Snapshot, panel: rc1_panel.Panel, links: dict[UUID, Link], *,
            pinned: str, events: tuple) -> testudo_daily.Tape:
    """Consume screened history and explicit reviewed book events. Never select by current symbol alone."""
    with localcontext() as context:
        context.prec = 64
        held, native = _bridge(prior, panel, links, pinned)
        owned = {lot.security_id for lot in prior.portfolio.book.holdings}
        if (any(not isinstance(e, v3_actions.Dividend) or e.security_id not in owned for e in events)
                or len({e.security_id for e in events}) != len(events)):
            raise _invalid()
        market, window = panel.closing_inputs(held)
        rows = {native[k].security_id: row.model_copy(update={"issuer_id": native[k].issuer_id})
                for k, row in market.securities.items()}
        prices = {native[k].security_id: _scaled(price, native[k]) for k, price in window.prices.items()}
        signals, quotes, tracks = {}, {}, {}
        for key in held:
            link = native[key]
            sid = link.security_id
            quote = market.quotes[key]
            rc1_prices.check_opening(quote.raw_open, quote.signal_open, panel.series[link.asset.asset_id].bars[-1])
            quotes[sid] = quote.model_copy(update={"signal_open": quote.signal_open * link.signal_scale})
            signals[sid] = Decimal(str(prices[sid]))
            track = window.owned[key]
            tracks[sid] = track.model_copy(update={"issuer": link.issuer_id,
                                                   "closes": tuple(_scaled(v, link) for v in track.closes)})
        market = market.model_copy(update=dict(securities=rows, quotes=quotes, signals=signals, events=events))
        window = window.model_copy(update=dict(owned=tracks, prices=prices))
        tape = testudo_daily.Tape(market=market, window=window)
        return testudo_daily.Tape.model_validate_json(tape.model_dump_json())


def _events(prior, links, catalog, groups):
    book = prior.portfolio.book
    day = prior.decision.next_open
    items = {link.security_id: link for link in links.values()}
    result = []
    for lot in (*book.holdings, *book.entries):
        link = items.get(lot.security_id)
        if not link:
            raise _invalid()
        names, codes = {link.asset.ticker}, {link.cusip} if link.cusip else set()
        rc1_actions.check_interval(groups, book.session, day, names, codes)
        for kind, records in groups.items():
            for row in records:
                if not rc1_actions.overlaps(kind, row, names, codes):
                    continue
                when = row.get("ex_date") or row.get("effective_date") or row["process_date"]
                if when != str(day):
                    continue
                if kind != "cash_dividends" or not link.cusip or lot in book.entries:
                    raise _invalid()
                listing = Listing(session=str(day), asset_id=link.asset.asset_id, ticker=link.asset.ticker,
                                  issuer_id=link.issuer_id, cusip=link.cusip)
                group = rc1_event_parser.parse(link.security_id, day, listing, [(kind, row, True)])
                entry = catalog.entries.get(link.asset.asset_id)
                if not entry or entry.asset != link.asset or group.pending(entry.decision):
                    raise _invalid()
                result.extend(item.event for item in group.evidence())
    return tuple(result)


def boundary_digest(day: date, capture: rc1_actions.Capture) -> str:
    """A reviewed historical seam has no contemporary daily receipt."""
    if (capture.start, capture.end) != action_window(day, day):
        raise _invalid()
    rc1_actions.check_families(capture.groups)
    rc1_actions._validate(capture.groups, capture.start, capture.end, set())
    return rc1_actions.fingerprint(f"testudo-boundary/{day}", capture.groups)


def _check_earlier(book, links, actions, previous):
    if book.holdings and previous is None:
        raise _invalid()
    held = {lot.security_id for lot in book.holdings}
    owners = [link for link in links.values() if link.security_id in held]
    names = {link.asset.ticker for link in owners}
    codes = {link.cusip for link in owners if link.cusip}
    check_earlier(book.session, names, codes, actions, previous)


def check_earlier(session, names, codes, actions, previous):

    def records(source):
        return {rc1_actions.fingerprint(kind, row) for kind, rows in source.groups.items() for row in rows
                if str(actions.start) <= row["process_date"] <= str(actions.end)
                and (row.get("ex_date") or row.get("effective_date") or row["process_date"]) <= str(session)
                and rc1_actions.overlaps(kind, row, names, codes)}

    if records(actions) != (records(previous) if previous else set()):
        raise PlanningRefused("TESTUDO_PRIOR_ACTION_CONFLICT", "Review earlier terms and the prior daily receipt")


def _announcement(kind, row, when):
    return Announcement(event=row["id"], due=session_input(when), processed=session_input(row["process_date"]),
                        fingerprint=rc1_actions.fingerprint(kind, row))


def watch_unheld(data, links, previous):
    """Carry future terms without evaluating unrelated stocks as holdings."""
    day = data.panel.catalog.session
    by_name, by_code = {}, {}
    for capture in (data.earlier, data.actions):
        if capture is None:
            continue
        for kind, rows in capture.groups.items():
            for row in rows:
                when = row.get("ex_date") or row.get("effective_date") or row["process_date"]
                if when <= str(day):
                    continue
                names = rc1_actions._symbols(row)
                codes = {v for k, v in row.items() if k.endswith("cusip") and v}
                for name, code in rc1_actions.deliveries(kind, row):
                    names.add(name)
                    codes.add(code)
                term = _announcement(kind, row, when)
                for index, values in ((by_name, names), (by_code, codes)):
                    for value in values:
                        if value:
                            index.setdefault(value, {})[term.fingerprint] = term
    for key, link in links.items():
        terms = {}
        if key not in data.outstanding:
            old = previous.get(key, link)
            terms = {a.fingerprint: a for a in (*old.watch, *old.outstanding) if a.due > day}
            terms.update(by_name.get(link.asset.ticker, {}))
            terms.update(by_code.get(link.cusip, {}))
        if terms or link.watch:
            links[key] = link.model_copy(update={"watch": tuple(terms[f] for f in sorted(terms))})


def check_announced(session, day, names, codes, actions, previous, *, carry=None):
    """The stateless rehearsal must stop if it cannot retain a future term."""
    def announced(source):
        for kind, records in source.groups.items():
            for row in records:
                when = row.get("ex_date") or row.get("effective_date") or row["process_date"]
                if when > str(session) and rc1_actions.overlaps(kind, row, names, codes):
                    yield _announcement(kind, row, when)

    pending = {a.event: a for a in announced(actions)}
    prior = tuple(announced(previous)) if previous else ()
    for item in (*prior, *(carry or ())):
        if item.event in pending:
            if pending[item.event] == item:
                continue
        elif carry is not None and item.processed < actions.start and item.due > day:
            pending[item.event] = item
            continue
        raise PlanningRefused("TESTUDO_ANNOUNCEMENT_CONFLICT", "Review changed or missing announced terms")
    return tuple(a for a in pending.values() if a.due > day)


@dataclass(frozen=True)
class Retained:
    panel: rc1_panel.Panel
    tape: testudo_daily.Tape
    actions: rc1_actions.Capture
    earlier: rc1_actions.Capture | None
    outstanding: dict[UUID, tuple[Announcement, ...]] | None = None


def retained(db, root: Path, prior: testudo_daily.Snapshot, previous: rc1_panel.History,
             links: dict[UUID, Link], *, pinned: str, receipt: bytes, prior_receipt: bytes | None = None,
             boundary: rc1_actions.Capture | None = None, boundary_sha256: str | None = None,
             rolling: bool = False, observation=None, prior_observation=None):
    """Assemble validated journal observations, falling back to a separate snapshot for legacy dates."""
    day = prior.decision.next_open
    before = prior.portfolio.book.session
    old = boundary
    if boundary is not None or boundary_sha256 is not None:
        if (prior_receipt is not None or previous.catalog is not None or boundary is None
                or boundary_digest(before, boundary) != boundary_sha256):
            raise _invalid()
    if prior_observation is not None:
        if (prior_receipt is None or prior_observation.receipt.session != before
                or prior_observation.receipt_sha256 != prior_receipt.hex()):
            raise _invalid()
        old = prior_observation.actions
    legacy_prior = prior_receipt is not None and prior_observation is None
    legacy = observation is None or legacy_prior
    if legacy and db is None:
        raise _invalid()
    with db.transaction() if legacy else nullcontext():
        if legacy:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if observation is None:
            (prices, actions), digest = rc1_daily.verified_receipt(db, root, day, now=datetime.now(timezone.utc))
            if digest != receipt:
                raise _invalid()
            catalog, _ = rc1_collect.inventory(db, day)
        else:
            if observation.receipt.session != day or observation.receipt_sha256 != receipt.hex():
                raise _invalid()
            prices, actions, catalog = observation.prices, observation.actions, observation.catalog
        if legacy_prior:
            (_, old), digest = rc1_daily.verified_receipt(db, root, before, now=datetime.now(timezone.utc))
            if digest != prior_receipt:
                raise _invalid()
    _check_earlier(prior.portfolio.book, links, actions, old)
    book = prior.portfolio.book
    required = {lot.security_id for lot in (*book.holdings, *book.entries)}
    scoped = [link for link in links.values() if link.security_id in required]
    outstanding = {link.asset.asset_id: check_announced(
        book.session, day, {link.asset.ticker}, {link.cusip} if link.cusip else set(),
        actions, old, carry=link.outstanding + link.watch if rolling else None) for link in scoped}
    events = _events(prior, links, catalog, actions.groups)
    panel = rc1_panel.assemble(catalog, prices, actions.groups, previous=previous)
    return Retained(panel, capture(prior, panel, links, pinned=pinned, events=events), actions, old, outstanding)
