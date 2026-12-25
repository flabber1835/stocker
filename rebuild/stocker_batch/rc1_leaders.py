"""Final signal prices for unheld leaders exchanged into a new listing."""

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from urllib.parse import quote
from uuid import UUID

from . import rc1_actions, rc1_evidence, rc1_leader_delivery
from .alpaca_data import MARKET_ZONE
from .alpaca_paper import PAPER_ORIGIN, parse_nonzero_uuid
from .planning import Contract, PlanningRefused, session_input
from .postgres import canonical_json
from .v3_feed import Listing


class Exchange(Contract):
    reference: str
    provider_id: UUID
    source: Listing
    successor: Listing


def _invalid():
    return PlanningRefused("RC1_LEADER_EXCHANGE_UNRESOLVED", "Check the retiring leaders and delivered stock")


def _review_required():
    return PlanningRefused("RC1_LEADER_REVIEW_REQUIRED", "Check the terminal observations")


def terminal_pin(review: bytes, inputs: bytes, marks: dict, confirmation: dict | None) -> str | None:
    """Bind terminal marks to the review and capture without changing either digest."""
    if marks == {} and confirmation is None:
        return None
    if not isinstance(marks, dict) or not marks or not review or not inputs:
        raise _review_required()
    data = dict(review=review.hex(), inputs=inputs.hex(), marks=marks, confirmation=confirmation)
    return sha256(b"rc1-terminal-leaders-v1\0" + canonical_json(data)).hexdigest()


def verify_terminal(evidence, review, inputs, marks, confirmation):
    expected = terminal_pin(review, inputs, marks, confirmation)
    if evidence.get("terminal_pin") != expected or ("terminal_pin" in evidence) != (expected is not None):
        raise _review_required()


def prepared_marks(db, day, account, key, digest, evidence):
    """Check the exact marks consumed by collection and projection, including after an interruption."""
    record = db.execute("""
        SELECT review, input_digest, leader_marks, leader_confirmation FROM stocker_rebuild.rc1_rehearsal
        WHERE session=%s AND account=%s AND request_id=%s AND plan_digest=%s
    """, (day, account, key, digest)).fetchone()
    if record is None:
        # Direct projections can use an opening without a scheduled rehearsal.
        if "terminal_pin" in evidence:
            raise _review_required()
        return {}
    verify_terminal(evidence, *record)
    return record[2]


def _index(groups, day, delivered=()):
    rc1_actions.check_families(groups)
    by_source = defaultdict(list)
    related = []
    for kind, rows in groups.items():
        for row in rows:
            rc1_actions.check_event_dates(row)
            when = row.get("ex_date") or row.get("effective_date")
            if kind == "redemptions" and not when:
                # Processing and payment cannot rule out a conflict on either side of an exchange.
                related.append((kind, row))
                continue
            if (when or row.get("process_date")) != day and row.get("id") not in delivered:
                continue
            related.append((kind, row))
            for key in ("symbol", "acquiree_symbol", "old_symbol", "source_symbol"):
                if row.get(key):
                    by_source[row[key]].append((kind, row))
    return by_source, related


def _terms(review, candidates, delivered=()):
    source, target = review.source, review.successor
    if len(candidates) != 1:
        raise _invalid()
    kind, row = candidates[0]
    rate = row.get("acquiree_rate")
    if (kind != "stock_mergers"
            or (row.get("effective_date") != str(target.session) and row.get("id") not in delivered)
            or parse_nonzero_uuid(row.get("id")) != review.provider_id
            or row.get("acquiree_symbol") != source.ticker or row.get("acquirer_symbol") != target.ticker
            or row.get("acquiree_cusip") != source.cusip or row.get("acquirer_cusip") != target.cusip
            or source.cusip == target.cusip or row.get("cash_rate") is not None
            or not isinstance(rate, Decimal) or not rate.is_finite() or rate <= 0
            or not isinstance(row.get("acquirer_rate"), Decimal) or row["acquirer_rate"] != rate):
        raise _invalid()


_STOCK_FIELDS = {
    "id", "process_date", "effective_date", "payable_date",
    "acquiree_symbol", "acquiree_cusip", "acquiree_rate",
    "acquirer_symbol", "acquirer_cusip", "acquirer_rate",
}


def _candidate(sid, asset, yesterday, catalog, symbols, candidates):
    if len(candidates) != 1:
        raise _invalid()
    kind, row = candidates[0]
    key = symbols.get(row.get("acquirer_symbol"))
    item = catalog.entries.get(key)
    if (kind != "stock_mergers" or row.keys() != _STOCK_FIELDS
            or row["process_date"] != str(catalog.session) or row["payable_date"] != str(catalog.session)
            or not item or item.since != catalog.session or item.observed != catalog.session
            or not parse_nonzero_uuid(row["id"])):
        raise _invalid()
    return Exchange(
        reference="Alpaca stock merger and CUSIP lookup", provider_id=row["id"],
        source=Listing(asset_id=asset.asset_id, issuer_id="SID:" + sid, ticker=asset.ticker,
                       session=yesterday, cusip=row["acquiree_cusip"]),
        successor=Listing(asset_id=key, issuer_id="SID:" + str(key), ticker=item.asset.ticker,
                          session=str(catalog.session), cusip=row["acquirer_cusip"]),
    )


def _check_scope(reviews, related):
    assets = {}
    for review in reviews:
        for listing, status in ((review.source, "inactive"), (review.successor, "active")):
            if assets.setdefault(listing.cusip, (listing, status)) != (listing, status):
                raise _invalid()
    tickers = {listing.ticker for listing, _ in assets.values()}
    matched = {review.provider_id for review in reviews}
    for kind, row in related:
        if parse_nonzero_uuid(row.get("id")) in matched:
            if rc1_actions.deliveries(kind, row):
                raise _invalid()
            continue
        if rc1_actions.overlaps(kind, row, tickers, assets):
            raise _invalid()
    return assets


def check_exchange_scope(groups, previous, day, reviews, *, related=None, delivery=None, root=None):
    """Use the same interval and exchange-day checks on a prepared opening."""
    if not reviews:
        return {}
    if related is None:
        delivered = rc1_leader_delivery.recheck(groups, day, reviews, delivery, root)
        actions, related = _index(groups, str(day), delivered)
        for review in reviews:
            _terms(review, actions[review.source.ticker], delivered)
    assets = _check_scope(reviews, related)
    rc1_actions.check_interval(groups, session_input(previous), day,
                               {item.ticker for item, _ in assets.values()}, assets.keys())
    return assets


def confirmation_time(day):
    stamp = datetime.now(timezone.utc)
    if stamp.astimezone(MARKET_ZONE).date() != day:
        raise _invalid()
    return stamp


def _confirm(reader, reviews, assets, day, venues):
    if reader is None:
        # An offline catch-up cannot confirm a past identity with a current lookup.
        raise _invalid()
    stamp = confirmation_time(day)
    for cusip, (listing, status) in assets.items():
        record = reader._get_json(PAPER_ORIGIN, "/v2/assets/" + quote(cusip, safe=""), {})
        stamp = confirmation_time(day)
        if (not rc1_evidence.asset_response(record) or record.get("class") != "us_equity"
                or record.get("status") != status or record.get("symbol") != listing.ticker
                or (listing.asset_id in venues and record.get("exchange") != venues[listing.asset_id])
                or parse_nonzero_uuid(record.get("id")) != listing.asset_id
                or record.get("cusip", cusip) != cusip):
            raise _invalid()
    return dict(confirmed_at=stamp.isoformat(),
                exchanges=[r.model_dump(mode="json") for r in reviews])


def terminal_marks(plan, previous, catalog, prices, groups, reviews, reader, *, sealed=None):
    leaders = plan["measurement_state"]["prices"]
    prior = {str(row.permanent_id or k): row for k, row in previous.items()}
    needed = {sid for sid in leaders.keys() - plan["action_tickers"].keys()
              if prior[sid].asset.asset_id not in catalog.entries}
    if not needed and not reviews:
        return {}, None
    delivered = {}
    if not reviews and reader is not None and sealed is not None:
        missing = {prior[sid].asset.ticker for sid in needed}
        delivered = rc1_leader_delivery.events(groups, catalog.session, missing)
    actions, related = _index(groups, str(catalog.session), delivered)
    symbols = {item.asset.ticker: key for key, item in catalog.entries.items()}
    if len(symbols) != len(catalog.entries):
        raise _invalid()
    automatic = not reviews
    if automatic:
        reviews = tuple(_candidate(sid, prior[sid].asset, plan["close_session"], catalog, symbols,
                                   actions[prior[sid].asset.ticker]) for sid in sorted(needed))
    if len(reviews) != len(needed) or len({r.source.cusip for r in reviews}) != len(reviews):
        raise _invalid()
    retiring = {r.source.ticker for r in reviews}
    marks, targets = {}, {}
    for review in reviews:
        source, target = review.source, review.successor
        row = previous.get(source.asset_id)
        sid = str(row.permanent_id or source.asset_id) if row else None
        item = catalog.entries.get(target.asset_id)
        if (sid not in needed or not review.reference.strip() or not target.asset_id.int
                or source.ticker != row.asset.ticker or source.issuer_id != "SID:" + sid
                or str(source.session) != plan["close_session"] or target.session != catalog.session
                or target.asset_id in previous or target.issuer_id != "SID:" + str(target.asset_id)
                or not item or item.asset.ticker != target.ticker or item.decision.status != "eligible"
                or symbols.get(source.ticker, target.asset_id) != target.asset_id
                or (target.ticker not in retiring and actions.get(target.ticker))
                or targets.setdefault(target.asset_id, target) != target):
            raise _invalid()
        needed.remove(sid)
        _terms(review, actions[source.ticker], delivered)
        before = row.bars[-1]
        quote = prices.equities.get(target.ticker)
        after = quote.bars[-1] if quote and quote.bars else None
        if (not before or before.session != source.session or before.signal_close != leaders[sid]
                or not after or after.session != target.session or not after.volume):
            raise _invalid()
        marks[sid] = float(after.raw_close * Decimal(str(before.signal_close)) / before.raw_close)
    assets = check_exchange_scope(groups, plan["close_session"], catalog.session, reviews, related=related)
    venues = {}
    if delivered:
        for r in reviews:
            if str(r.provider_id) in delivered:
                venues[r.source.asset_id] = previous[r.source.asset_id].asset.exchange
                venues[r.successor.asset_id] = catalog.entries[r.successor.asset_id].asset.exchange
    confirmation = _confirm(reader, reviews, assets, catalog.session, venues) if automatic else None
    if delivered:
        confirmation["delivery"] = rc1_leader_delivery.prove(
            *sealed, plan, previous, catalog.session, reviews, delivered, reader)
        confirmation["confirmed_at"] = confirmation_time(catalog.session).isoformat()
    return marks, confirmation
