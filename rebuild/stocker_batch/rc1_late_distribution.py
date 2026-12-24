"""Offline proof for a reviewed distribution of already-listed shares at formation."""

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Literal
from uuid import UUID

from . import rc1_actions, rc1_backtest, rc1_cold_start, rc1_evidence, rc1_formation, rc1_history
from .alpaca_paper import parse_nonzero_uuid
from .planning import Contract, PlanningRefused, Positive, Session, closing_calendar, session_input
from .postgres import unique_keys
from .ranking import Name
from .v3_pending import Digest


def require(ok):
    if not ok:
        raise PlanningRefused("RC1_PRIOR_ACTION_CONFLICT", "Verify the dated distribution and replay")


class Party(Contract):
    asset: UUID
    ticker: Name
    cusip: str


class Review(Contract):
    """An operator attests the terms. A repeating vendor symbol cannot establish them."""

    kind: Literal["existing-shares-unchanged-delivery-basis-v1"]
    formation: Digest
    receipt: Digest
    event: Digest
    evidence: Digest
    parent: Party
    distributed: Party
    ex: Session
    ratio: Positive


def boundary(review, groups):
    a, b = review.parent, review.distributed
    require(a.asset.int and b.asset.int and a.asset != b.asset and a.ticker != b.ticker
            and a.cusip != b.cusip and all(rc1_evidence.valid_cusip(p.cusip) for p in (a, b)))
    rows = [(kind, row) for kind, batch in groups.items() for row in batch
            if rc1_actions.overlaps(kind, row, {a.ticker, b.ticker}, {a.cusip, b.cusip})]
    require(len(rows) == 1)
    kind, row = rows[0]
    require(kind == "spin_offs" and rc1_actions.fingerprint(kind, row) == review.event
            and parse_nonzero_uuid(row.get("id"))
            and row.get("source_symbol") == row.get("new_symbol") == a.ticker
            and row.get("source_cusip") == row.get("new_cusip") == a.cusip
            and row.get("ex_date") == str(review.ex)
            and row.get("effective_date") in (None, str(review.ex))
            and row.get("record_date") == str(review.ex) and row.get("payable_date")
            and session_input(row["payable_date"]) >= review.ex
            and all(isinstance(row.get(k), Decimal) and row[k].is_finite() for k in ("source_rate", "new_rate"))
            and row["source_rate"] == 1 and row["new_rate"] == review.ratio
            and row.keys() <= {"id", "ex_date", "source_symbol", "new_symbol", "source_cusip",
                               "new_cusip", "new_rate", "source_rate", "record_date",
                               "effective_date", "payable_date", "process_date"})
    events = rc1_history.action_index(groups)
    parents = events.get(a.ticker, ())
    require(len(parents) == 1 and parents[0].identity == review.event and not events.get(b.ticker))
    return parents[0]


def _attest(review, evidence, catalog):
    require(sha256(evidence).hexdigest() == review.evidence)
    record = json.loads(evidence, object_pairs_hook=unique_keys)
    require(record["terms"] == review.model_dump(mode="json", exclude={"evidence"})
            and record.keys() <= {"terms", "issuer_filing", "issuer_confirmation", "directory",
                                 "original_discrepancy", "observed_at", "parent", "distributed"})
    for url in (record["issuer_filing"], record.get("issuer_confirmation", record["issuer_filing"])):
        require(re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/[0-9]+/(?:[0-9]+/)?[\w.-]+\.html?", url))
    if "directory" in record:
        require(re.fullmatch(r"https://www\.sec\.gov/files/investment/[\w.-]+\.txt", record["directory"]))
    if "original_discrepancy" in record:
        require(re.fullmatch("[0-9a-f]{64}", record["original_discrepancy"]))
    if "observed_at" in record:
        require(re.fullmatch("[0-9T:+.-]{19,40}", record["observed_at"]))
    for role in ("parent", "distributed"):
        party = getattr(review, role)
        entry = catalog.entries.get(party.asset)
        require(entry and entry.asset.asset_id == party.asset and entry.asset.ticker == party.ticker
                and record[role].keys() == {"id", "symbol", "exchange", "class", "status", "cusip"}
                and record[role].get("cusip") == party.cusip
                and rc1_evidence.matches(record[role], entry.asset, party.cusip))


def _absent(review, identifier, groups):
    symbols = {review.parent.ticker, review.distributed.ticker}
    codes = {review.parent.cusip, review.distributed.cusip}
    for kind, rows in groups.items():
        for row in rows:
            require(parse_nonzero_uuid(row.get("id")) != identifier)
            if (row.get("ex_date") or row.get("effective_date")) == str(review.ex):
                require(not rc1_actions.overlaps(kind, row, symbols, codes))


def _trace(panel, alternate, cash, review):
    sid = str(review.parent.asset)
    preceding = panel.days[panel.days.index(review.ex) - 1]
    prior = rc1_backtest.sessions(panel, cash)
    changed = rc1_backtest.sessions(alternate, cash)
    for left, right in zip(prior, changed, strict=True):
        if left.market.session >= review.ex:
            for book in (left.prior, left.current.book):
                require(all(lot.security_id != sid for lot in (*book.holdings, *book.entries, *book.claims))
                        and all(r.notice.asset_id != review.parent.asset and r.notice.security_id != sid
                                and r.notice.cusip != review.parent.cusip for r in book.pending))
        if left.market.session >= preceding:
            require(sid not in left.state.prices)
        require(left.index == right.index and left.current == right.current
                and left.state == right.state and left.peak == right.peak
                and left.observation == right.observation and left.decision == right.decision
                and left.continued == right.continued)
        yield right


def _compare(panel, cash, review, event, report):
    ticker = review.parent.ticker
    require(review.ex in panel.days[300:] and not any(
        e.session >= review.ex for p in (review.parent, review.distributed)
        for e in panel.boundaries.get(p.ticker, ())))
    for party in (review.parent, review.distributed):
        key = str(party.asset)
        stock = panel.stocks.get(key)
        require(stock and stock.asset.ticker == party.ticker and stock.first < review.ex)
        for i in range(panel.days.index(review.ex) - 1, len(panel.days)):
            bar = stock.bars[i]
            require(bar and bar.volume and bar.signal_close == float(bar.raw_close))
    events = (*panel.boundaries.get(ticker, ()), event)
    alternate = replace(panel, boundaries=panel.boundaries | {ticker: events})
    replay = rc1_formation._report(panel, cash, _trace(panel, alternate, cash, review), rc1_formation.VERSION)
    require(all(report[k] == v for k, v in replay.items()))
    return alternate


@dataclass(frozen=True)
class Proof:
    review: Review
    original: bytes
    daily: bytes
    evidence: bytes


def prove(directory: Path, review: Review, db, root: Path, day: date, *, evidence: bytes) -> Proof:
    """Recreate the pinned panel and compare every decision before any publication."""
    from . import rc1_collect, rc1_daily, rc1_handover, wealth_v3

    previous = closing_calendar(day).previous_session(day).date()
    with db.transaction():
        db.execute("SET TRANSACTION READ ONLY")
        row = rc1_collect.latest(db)
        require(row and row[:3] == (previous, True, rc1_collect.FORMATION + review.formation))
        rc1_collect.verify_capture(row)
        captured, seal = rc1_daily.verified_receipt(db, root, day, now=rc1_formation.inputs.now())
        require(review.receipt == seal.hex())
        event = boundary(review, captured[1].groups)
        catalog, _ = rc1_collect.inventory(db, day)
        _attest(review, evidence, catalog)
        seed = db.execute("""
            SELECT seed FROM stocker_rebuild.rc1_publication WHERE session=%s AND capture=%s
        """, (previous, row[3])).fetchone()
        require(seed and seed[0] is not None)
    cash = Decimal(seed[0])
    summary, report, panel = rc1_cold_start._calculate(directory, previous, cash, verify=True, evidence=None)
    require(summary["sha256"] == review.formation and report["version"] == rc1_formation.VERSION
            and report.get("action_scope") == rc1_actions.DELIVERY_SCOPE)
    book = wealth_v3.Book.model_validate(report["book"])
    original = rc1_handover._capture(panel, book, row[2])[0]
    require(original == row[3])
    with rc1_cold_start._locked(directory):
        prior = rc1_actions.capture(directory / "actions", None, panel.days[0], previous)
        require(rc1_cold_start._receipt(directory) == report["inputs"])
    identifier, = (parse_nonzero_uuid(r["id"]) for r in captured[1].groups["spin_offs"]
                   if rc1_actions.fingerprint("spin_offs", r) == review.event)
    _absent(review, identifier, prior.groups)
    for party in (review.parent, review.distributed):
        entry = catalog.entries.get(party.asset)
        stock = panel.stocks.get(str(party.asset))
        require(entry and stock and entry.asset == stock.asset and entry.decision
                and entry.decision == panel.classifications.get(party.asset))
    _compare(panel, cash, review, event, report)
    return Proof(review, original, rc1_collect.input_digest(*captured), evidence)


def reviewed_proof(db, root, day, directory, data, digest):
    require(sha256(data).hexdigest() == digest)
    terms = json.loads(data, object_pairs_hook=unique_keys)["terms"]
    review = Review(**terms, evidence=digest)
    return prove(directory, review, db, root, day, evidence=data)


def correct(db, root, day, proof, row, previous, plan, opening, captured):
    """Rebind the proof inside the publishing transaction, before ordinary continuity checks."""
    from . import rc1_collect, rc1_daily

    review = proof.review
    formation = plan.get("formation") or {}
    require(row[1] and row[2] == rc1_collect.FORMATION + review.formation and row[3] == proof.original
            and formation.get("sha256") == review.formation and formation.get("capture") == proof.original.hex()
            and rc1_collect.input_digest(*captured) == proof.daily)
    _, seal = rc1_daily.verified_receipt(db, root, day, expected=proof.daily)
    require(seal.hex() == review.receipt)
    catalog, _ = rc1_collect.inventory(db, day)
    _attest(review, proof.evidence, catalog)
    for party in (review.parent, review.distributed):
        entry = catalog.entries[party.asset]
        require(entry.observed == entry.since == day and entry.decision.status == "eligible"
                and previous.series[party.asset].asset == entry.asset)
    key = review.parent.asset
    sid = str(key)
    require(sid not in plan["action_tickers"] and sid not in plan["measurement_state"]["prices"]
            and sid not in opening["listings"])
    groups = captured[1].groups
    rc1_history.verify_split_versions(previous.series, groups)
    event = boundary(review, groups)
    old = previous.series.get(key)
    require(old and old.asset == catalog.entries[key].asset and old.valid_from < event.session <= old.valid_through
            and not old.permanent_id and old.signal_scale == 1 and not old.acquisitions
            and any(b and b.session == event.session for b in old.bars))
    fresh = rc1_history.screen(old, {old.asset.ticker: (event,)}, old.valid_through)
    require(fresh.bars == tuple(b if b and b.session > event.session else None for b in old.bars))
    return replace(previous, series=previous.series | {key: fresh})
