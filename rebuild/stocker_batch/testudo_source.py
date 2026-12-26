"""Bind one Testudo decision to the independently retained daily observation."""

from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, localcontext
from math import isfinite
from uuid import UUID

import psycopg

from . import testudo_daily as daily, testudo_evidence, testudo_roll as roll
from .alpaca_paper import PaperReadBlocked
from .postgres import canonical_json
from .testudo_scaling import Mark
from .v3_allocation import BILL
from .wealth_v3 import Market


def _require(ok):
    if not ok:
        raise PaperReadBlocked("TESTUDO_CLOSE_UNVERIFIED")


@dataclass(frozen=True, repr=False)
class Source:
    journal: str
    origin: str
    candidate: str
    tip: str
    account: UUID
    bill: UUID


@dataclass(frozen=True, repr=False)
class Close:
    source: Source
    parent: str
    receipt: str
    state: daily.Snapshot
    market: Market
    marks: dict[str, Mark]
    instruments: dict
    nav: Decimal


def _mark(record, symbol, key):
    bar, = record.prices.equities[symbol].bars
    _require(bar and bar.session == record.receipt.session and bar.volume
             and isfinite(bar.volume) and bar.volume > 0 and key.int)
    return Mark(session=bar.session, symbol=symbol, asset_id=key, raw_close=bar.raw_close)


def _assemble(source, saved, parent, market, record):
    state = saved.tip.state
    book = state.portfolio.book
    day = book.session
    _require(record.catalog.session == record.receipt.session == market.session == day
             and saved.boundary == canonical_json(dict(session=str(day), receipt=record.receipt_sha256))
             and (record.predecessor is None or record.predecessor == parent))
    links = roll._LINKS.validate_json(saved.links)
    lots = (*book.holdings, *book.entries)
    ids = {lot.security_id: lot.issuer_id for lot in lots}
    _require(len(ids) == len(lots) and BILL not in ids)
    marks = {BILL: _mark(record, BILL, source.bill)}
    instruments = {}
    for key, item in record.eligible.items():
        link = links.get(key)
        if not link or link.security_id not in ids:
            continue
        sid, symbol = link.security_id, item.asset.ticker
        _require(sid not in marks and item.asset == link.asset and key == link.asset.asset_id
                 and link.issuer_id == ids[sid] and item.since and item.since <= day
                 and link.figi == (item.decision.composite, item.decision.share_class))
        row = market.securities.get(sid)
        mark = _mark(record, symbol, key)
        _require(row and row.ticker == symbol and row.issuer_id == ids[sid] and row.raw_close == mark.raw_close)
        marks[sid] = mark
        instruments[symbol] = item.asset, item.decision, item.since
    _require(marks.keys() == ids.keys() | {BILL} and len(instruments) == len(ids)
             and BILL not in instruments and len({mark.asset_id for mark in marks.values()}) == len(marks))
    with localcontext() as ctx:
        ctx.prec = 64
        nav = book.cash + sum(c.amount for c in book.claims)
        for lot in book.holdings:
            nav += lot.shares * marks[lot.security_id].raw_close
    _require(nav > 0 and float(nav) == state.signals.navs[-1])
    return Close(source, parent, record.receipt_sha256, state, market, marks, instruments, nav)


@contextmanager
def locked(source: Source, opening):
    """Keep the strategy writer out until the execution caller releases this snapshot."""
    with psycopg.connect(source.journal, connect_timeout=5) as db:
        db.read_only = True
        db.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
        db.execute("SET LOCAL lock_timeout = '2s'")
        daily._lock(db)
        tip, parent, raw = daily._latest(db, source.origin)
        _require(tip.key == source.tip and raw and tip.state.decision.next_open == opening)
        saved = roll._read_tip(db, tip, source.origin, source.candidate, compact=True)
        record = testudo_evidence.read(db, tip.state.signals.session)
        yield _assemble(source, saved, parent, daily.Tape.model_validate_json(raw).market, record)
