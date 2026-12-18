"""Read-only, session-specific Alpaca action evidence for offline RC1."""

from datetime import date
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, Field

from .alpaca_data import MarketData, action_window, symbol_batches
from .alpaca_paper import parse_nonzero_uuid
from .paper_orders import valid_paper_symbol
from .planning import Contract, DividendAmount, PlanningRefused, Session, closing_calendar, session_input
from .ranking import Name
from .rc1_event_terms import Evidence, Listing, MERGERS, _terms as _terms, refuse
from .v3_actions import CashDeal, Dividend
from .v3_allocation import BILL
from .v3_distributions import Conversion
from . import rc1_actions, rc1_event_parser, v3_pending
from .rc1_dividend_resolution import Witness
from .rc1_pending_prices import Pair


class OrdinaryUSD(Contract):
    per_share: DividendAmount
    payable: Session


class Payment(OrdinaryUSD):
    provider_id: UUID


Payments = Annotated[tuple[Payment, ...], Field(min_length=2)]


def ordinary_terms(evidence):
    """Preserve the original singleton review and identify every member of a group."""
    groups = {}
    for item in evidence:
        if isinstance(item.event, Dividend):
            groups.setdefault(item.event.security_id, []).append(item)
    result = {}
    for sid, items in groups.items():
        if len(items) == 1:
            item = items[0]
            result[sid] = OrdinaryUSD(per_share=str(item.event.per_share), payable=str(item.payable))
            continue
        ids = [item.event.source for item in items]
        if (ids != sorted(set(ids)) or len({(i.event.per_share, i.payable) for i in items}) != len(items)
                or not all(parse_nonzero_uuid(identifier) for identifier in ids)):
            raise refuse()
        result[sid] = tuple(Payment(provider_id=i.event.source, per_share=str(i.event.per_share),
                                    payable=str(i.payable)) for i in items)
    return result


class DeferredReview(Contract):
    evidence_sha256: v3_pending.Digest
    decided_at: AwareDatetime


class DistributionReview(Contract):
    reference: Name
    session: Session
    listings: dict[Name, Listing]
    ordinary: dict[Name, OrdinaryUSD | Payments]
    unresolved: tuple[Name, ...]
    pending: tuple[v3_pending.Notice, ...] = Field(default=(), exclude_if=lambda rows: not rows)
    releases: tuple[v3_pending.Release, ...] = Field(default=(), exclude_if=lambda rows: not rows)
    witnesses: dict[Name, Witness] = Field(default_factory=dict, exclude_if=lambda items: not items)
    pending_prices: dict[Name, Pair] = Field(default_factory=dict, exclude_if=lambda items: not items)
    deferred: DeferredReview | None = Field(default=None, exclude_if=lambda item: item is None)

    def require_automatic(self):
        if (bool(self.releases) != bool(self.witnesses)
                or self.pending_prices.keys() != {n.security_id for n in self.pending}):
            raise refuse()
        if self.pending or self.releases or self.deferred:
            from . import rc1_daily
            from .rc1_rehearsal import Settlement

            if rc1_daily.automatic_digest(self.reference) is None:
                raise refuse()
            rc1_daily.check_automatic(self, Settlement())

    def compare(self, session, evidence):
        if (not self.reference.strip() or self.session != session
                or self.unresolved or self.ordinary != ordinary_terms(evidence)):
            raise PlanningRefused("RC1_DISTRIBUTION_DISCREPANCY", "Review the dated distribution terms")
        self.require_automatic()
        if self.pending:
            sids = [n.security_id for n in self.pending]
            if (sids != sorted(set(sids)) or BILL in sids or not set(sids) <= self.listings.keys()
                    or any(t.event.security_id in sids for t in evidence)):
                raise refuse()
            for notice in self.pending:
                listing = self.listings[notice.security_id]
                if (notice.ex != session or listing.session != session or notice.asset_id != listing.asset_id
                        or notice.cusip != listing.cusip):
                    raise refuse()


class Rename(Contract):
    security_id: Name
    effective: Session
    previous: Name
    provider_id: UUID
    reference: Name


class SplitChange(Contract):
    security_id: Name
    previous: Listing
    current: Listing
    provider_id: UUID
    ratio: Annotated[Decimal, Field(gt=0, lt=1, allow_inf_nan=False)]
    reference: Name


class ReviewedDeal(Contract):
    reference: Name
    effective: Session
    terms: CashDeal | Conversion
    successor: Listing | None = None


def _check_name(row, session, processed, listings, by_symbol, pending):
    start, end = action_window(session, session)
    identifier = parse_nonzero_uuid(row.get("id"))
    if not identifier or not start <= processed <= end or row.get("stock_movements"):
        raise refuse()
    old, new = row.get("old_symbol"), row.get("new_symbol")
    current = pending.pop(identifier, None)
    if current:
        listing = listings[current.security_id]
        if (old != current.previous or new != listing.ticker or processed != session
                or row.get("effective_date", str(session)) != str(session)
                or row.get("old_cusip") != listing.cusip or row.get("new_cusip") != listing.cusip):
            raise refuse()
        return
    # An already completed or future rename may overlap the processing window.
    active, other = (old, new) if processed > session else (new, old)
    if (processed == session or row.get("effective_date", str(processed)) != str(processed)
            or active not in by_symbol or other in by_symbol
            or row.get("old_cusip") != listings[by_symbol[active]].cusip
            or row.get("new_cusip") != listings[by_symbol[active]].cusip):
        raise refuse()


def observe(market: MarketData, session: date, listings: dict[str, Listing],
            reviews: tuple[ReviewedDeal, ...] = (), *, renames: tuple[Rename, ...] = (),
            split_changes: tuple[SplitChange, ...] = (), allow_groups: bool = False) -> tuple[Evidence, ...]:
    """Only the reviewed security scope, including pending trades, is requested."""
    return _observe(market, session, listings, reviews, renames, split_changes, allow_groups, ())


def reviewed(market, session, review, reviews=(), *, renames=(), split_changes=()) -> tuple[Evidence, ...]:
    """Match every notice to the exact dated cash group. Return only the usual posting terms."""
    if (review.pending or review.releases) and (reviews or renames or split_changes):
        raise refuse()
    items = _observe(market, session, review.listings, reviews, renames, split_changes, True, review.pending)
    review.compare(session, items)
    return items


def _observe(market, session, listings, reviews, renames, split_changes, allow_groups, notices):
    delayed = {n.security_id: n for n in notices}
    if len(delayed) != len(notices) or not delayed.keys() <= listings.keys():
        raise refuse()
    successors = {}
    for review in reviews:
        if isinstance(review.terms, Conversion):
            sid = review.terms.delivered
            if (not review.successor or sid == review.terms.security_id or sid in successors
                    or sid in listings and listings[sid] != review.successor):
                raise refuse()
            successors[sid] = review.successor
    listings = listings | successors
    by_symbol = {row.ticker: sid for sid, row in listings.items()}
    if (len(by_symbol) != len(listings)
            or len({r.cusip for r in listings.values()}) != len(listings)
            or len({r.asset_id for r in listings.values()}) != len(listings)
            or any(not sid.strip() or row.session != session or not row.asset_id.int
                   or not valid_paper_symbol(row.ticker) for sid, row in listings.items())):
        raise refuse()
    start, end = action_window(session, session)
    expected = {r.terms.security_id: r for r in reviews}
    if len(expected) != len(reviews):
        raise refuse()
    pending = {r.provider_id: r for r in renames}
    aliases = {r.previous for r in renames}
    if (len(pending) != len(renames) or len(aliases) != len(renames)
            or len({r.security_id for r in renames}) != len(renames) or aliases & by_symbol.keys()
            or any(r.security_id not in listings or r.security_id in successors or r.effective != session
                   or not r.provider_id.int or not r.reference.strip() or not valid_paper_symbol(r.previous)
                   for r in renames)):
        raise refuse()
    changes = {r.security_id: r for r in split_changes}
    if split_changes:
        old_cusips = {r.previous.cusip for r in split_changes}
        retired_ids = {r.previous.asset_id for r in split_changes if r.previous.asset_id != r.current.asset_id}
        if (len(changes) != len(split_changes) or len(old_cusips) != len(split_changes)
                or old_cusips.intersection(row.cusip for row in listings.values())
                or any(r.security_id in changes for r in renames)
                or retired_ids.intersection(row.asset_id for row in listings.values())
                or any(r.current != listings.get(sid) or not r.reference.strip()
                       or r.previous.session >= session or not r.previous.asset_id.int
                       or r.previous.ticker != r.current.ticker or r.previous.issuer_id != r.current.issuer_id
                       for sid, r in changes.items())):
            raise refuse()
    acquiring = set()
    result = {}
    ids = set(pending)
    # The local capture can expose a participant by CUSIP alone.
    # Never add private selector fields to the provider query.
    options = {}
    names = by_symbol.keys() | aliases
    if isinstance(market, rc1_actions.Capture) and names:
        previous = closing_calendar(session).previous_session(session).date()
        identities = [*listings.values(), *(r.previous for r in split_changes)]
        rc1_actions.check_interval(market.groups, previous, session, names, {r.cusip for r in identities})
    for batch in symbol_batches(names):
        if isinstance(market, rc1_actions.Capture):
            options["cusips"] = {r.cusip for r in identities if r.ticker in batch}
        payload = market.get("/v1/corporate-actions", {
            "symbols": ",".join(batch), "start": start.isoformat(), "end": end.isoformat(),
            "data_quality": "all", "limit": 1000,
        }, **options)
        groups = payload.get("corporate_actions")
        if not isinstance(groups, dict):
            raise refuse()
        for kind, rows in groups.items():
            if not isinstance(rows, list):
                raise refuse()
            for row in rows:
                if not isinstance(row, dict):
                    raise refuse()
                rc1_actions.check_reorganization_dates(kind, row)
                try:
                    processed = session_input(row.get("process_date"))
                    if kind == "name_changes":
                        _check_name(row, session, processed, listings, by_symbol, pending)
                        continue
                    when = session_input(row.get("ex_date") or row.get("effective_date"))
                except ValueError:
                    raise refuse() from None
                if (kind in ("forward_splits", "reverse_splits")
                        and row.get("effective_date") not in (None, row.get("ex_date"))):
                    raise refuse()
                if not start <= processed <= end:
                    raise refuse()
                if kind in MERGERS and row.get("acquiree_symbol") in batch:
                    acquired = row["acquiree_symbol"]
                    if acquired in acquiring or row.get("effective_date") != when.isoformat():
                        raise refuse()
                    acquiring.add(acquired)
                if when != session:
                    continue
                if row.get("stock_movements"):
                    raise refuse()
                symbol = row.get("acquiree_symbol" if kind in MERGERS else "symbol")
                identifier = parse_nonzero_uuid(row.get("id"))
                if symbol not in batch or symbol not in by_symbol or not identifier or identifier in ids:
                    raise refuse()
                sid = by_symbol[symbol]
                if sid in successors or sid in result and not allow_groups:
                    raise refuse()
                ids.add(identifier)
                result.setdefault(sid, []).append((kind, row, True))
    if pending or (expected.keys() | changes.keys() | delayed.keys()) - result.keys():
        raise refuse()
    evidence = []
    for sid, records in sorted(result.items()):
        if len(records) > 1 and any(rename.security_id == sid for rename in renames):
            raise refuse()
        group = rc1_event_parser.parse(sid, session, listings[sid], records,
                                       change=changes.get(sid), deal=expected.get(sid))
        if sid in delayed:
            if group.kind != "cash_dividends":
                raise refuse()
            v3_pending.match(delayed[sid], session, listings[sid], group.rows)
        else:
            evidence.extend(group.evidence())
    return tuple(evidence)
