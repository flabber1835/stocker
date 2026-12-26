"""Rehearse a retained day after collection, with no broker or order transport."""

from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import re
from uuid import UUID

from pydantic import TypeAdapter

from . import alpaca_data, rc1_actions, rc1_panel
from . import testudo_collection as collection, testudo_cycle as cycle
from .planning import PlanningRefused
from .postgres import canonical_json
from .v3_allocation import BILL

_HISTORY = TypeAdapter(rc1_panel.History)


def history_digest(previous: rc1_panel.History) -> str:
    return sha256(_HISTORY.dump_json(previous, warnings="error")).hexdigest()


def _invalid():
    return PlanningRefused("TESTUDO_BATCH_CONFLICT", "Review the previous panel and Treasury evidence")


def _income(data, session, day, cusip, announcement):
    names, codes = {BILL}, {cusip}
    if data.earlier is None or not re.fullmatch("[A-Z0-9@#*]{9}", cusip):
        raise _invalid()
    collection.check_earlier(session, names, codes, data.actions, data.earlier)
    collection.check_announced(session, day, names, codes, data.actions, data.earlier)
    groups = data.actions.groups
    rc1_actions.check_interval(groups, session, day, names, codes)
    events = []
    for kind, records in groups.items():
        for row in records:
            if not rc1_actions.overlaps(kind, row, names, codes):
                continue
            field = rc1_actions.ACTION_FAMILIES[kind][0]
            if not field or not row.get(field):
                raise _invalid()
            if row[field] == str(day):
                events.append((kind, row))
    if not events and announcement is None:
        return Decimal(0)
    if (len(events) != 1 or events[0][0] != "cash_dividends" or not announcement
            or not alpaca_data.is_cash_dividend(announcement, names)):
        raise _invalid()
    event = alpaca_data.confirmed_dividend(BILL, day, announcement)
    if event.cusip != cusip or not alpaca_data.processed_dividend_matches(events[0][1], event, day):
        raise _invalid()
    return event.cash_per_share


def append(collector, db, root: Path, previous: rc1_panel.History, links: dict[UUID, collection.Link], *,
           origin: str, predecessor: str, history_sha256: str, pinned: str, receipt: bytes,
           bill_cusip: str, announcement: dict | None, prior_receipt: bytes | None = None,
           boundary: rc1_actions.Capture | None = None, boundary_sha256: str | None = None):
    """Roll an approved history and atomically append to a separate research journal."""
    if collector is db or history_digest(previous) != history_sha256:
        raise _invalid()
    tip = cycle.resume(db, origin=origin)
    prior = tip.shadow.state
    session, day = prior.portfolio.book.session, prior.decision.next_open
    if (tip.key != predecessor or max(previous.spy, default=None) != session
            or (previous.catalog is None) != (boundary is not None)
            or boundary is not None and predecessor != origin
            or previous.catalog is not None and (previous.catalog.session != session or prior_receipt is None)):
        raise _invalid()
    data = collection.retained(collector, root, prior, previous, links, pinned=pinned, receipt=receipt,
                               prior_receipt=prior_receipt, boundary=boundary, boundary_sha256=boundary_sha256)
    quotes = data.panel.prices.equities.get(BILL)
    bar = quotes and quotes.bars and quotes.bars[-1]
    if (not bar or bar.session != day or not bar.volume or not quotes.raw_open
            or quotes.signal_open != quotes.raw_open or bar.signal_close != float(bar.raw_close)):
        raise _invalid()
    payment = _income(data, session, day, bill_cusip, announcement)
    evidence = dict(previous=history_sha256, links=pinned, current=receipt.hex(), bill=bill_cusip,
                    earlier=prior_receipt.hex() if prior_receipt is not None else boundary_sha256,
                    announcement=rc1_actions.fingerprint(BILL, announcement))
    saved = cycle.append(db, data.tape.model_dump_json().encode(), origin=origin, predecessor=predecessor,
                         bill_open=quotes.raw_open, bill_close=bar.raw_close, bill_per_share=payment,
                         evidence_sha256=sha256(canonical_json(evidence)).hexdigest())
    return data.panel, saved
