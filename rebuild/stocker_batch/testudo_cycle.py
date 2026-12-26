"""Replay a verified Testudo market close and its separate simulated account atomically."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from hashlib import sha256

from pydantic import ConfigDict, Field

from . import testudo_daily as daily, testudo_opening as fills
from .planning import Contract, SHADOW_ENTRY_FACTOR, SHADOW_SALE_FACTOR
from .v3_allocation import BILL
from .wealth_v3 import Market

_TABLE = "testudo_research.cycles"


class _Source(Contract):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    evidence_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bill_close: Decimal = Field(gt=0)
    bill_open: Decimal | None = Field(gt=0)
    bill_per_share: Decimal | None = Field(ge=0)


class _Record(Contract):
    source: _Source
    seed_market: Market | None
    opening: fills.Result | None
    equity_close: Decimal


@dataclass(frozen=True)
class Saved:
    key: str
    shadow: daily.Saved
    account: fills.Account
    opening: fills.Result | None
    equity_close: Decimal
    bill_close: Decimal


def _saved(key, shadow, record):
    account = record.opening.account if record.opening else fills.Account(cash=record.equity_close)
    return Saved(key, shadow, account, record.opening, record.equity_close, record.source.bill_close)


def _digest(parent, shadow, payload):
    return sha256(b"testudo-cycle/1\0" + (parent or "").encode() + shadow.encode() + payload).hexdigest()


def _insert(db, parent, shadow, record):
    payload = record.model_dump_json().encode()
    key = _digest(parent, shadow.key, payload)
    db.execute(f"INSERT INTO {_TABLE} (key,parent,shadow,payload) VALUES (%s,%s,%s,%s)",
               (key, parent, shadow.key, payload))
    return _saved(key, shadow, record)


def initialize(db, *, origin: str, close_market: Market, cash: Decimal,
               bill_close: Decimal, evidence_sha256: str) -> Saved:
    """Bind uninvested cash to the initial shadow. Retain this distinct cycle key."""
    source = _Source(evidence_sha256=evidence_sha256, bill_close=bill_close, bill_open=None, bill_per_share=None)
    with db.transaction():
        shadow = daily.resume(db, origin=origin)
        portfolio = shadow.state.portfolio
        if (shadow.key != origin or close_market.session != portfolio.book.session
                or portfolio.elapsed < 126 or not portfolio.book.initialized
                or not isinstance(cash, Decimal) or not cash.is_finite() or cash <= 0):
            raise ValueError("expected a mature initial shadow and cash")
        book = portfolio.book
        for lot in (*book.holdings, *book.entries):
            mark = close_market.securities.get(lot.security_id)
            if not mark or not mark.raw_close or mark.issuer_id != lot.issuer_id:
                raise ValueError("invalid initial market")
        with localcontext() as ctx:
            ctx.prec = 64
            nav = book.cash + sum(c.amount for c in book.claims)
            nav += sum(lot.shares * close_market.securities[lot.security_id].raw_close for lot in book.holdings)
            if float(nav) != shadow.state.signals.navs[-1]:
                raise ValueError("inconsistent initial shadow valuation")
        record = _Record(source=source, seed_market=close_market, opening=None, equity_close=cash)
        db.execute(f"""CREATE TABLE {_TABLE} (
            key text PRIMARY KEY, parent text UNIQUE REFERENCES {_TABLE}(key),
            shadow text UNIQUE NOT NULL REFERENCES testudo_research.closes(key), payload bytea NOT NULL)""")
        return _insert(db, None, shadow, record)


def _latest(db, origin):
    daily._lock(db)
    prior = None
    with db.cursor(name="testudo_cycles") as cur:
        cur.itersize = 8
        cur.execute(f"""SELECT c.key,c.parent,c.shadow,c.payload FROM {_TABLE} c
                        JOIN testudo_research.closes d ON c.shadow=d.key ORDER BY d.session""")
        for key, parent, shadow_key, payload in cur:
            if prior is None:
                shadow_origin = shadow_key
                if key != origin:
                    raise ValueError("wrong Testudo cycle origin")
            if parent != prior or key != _digest(parent, shadow_key, payload):
                raise ValueError("broken account chain")
            prior = key
    if prior is None:
        raise ValueError("missing account seed")
    shadow, _, data = daily._latest(db, shadow_origin)
    if shadow.key != shadow_key:
        raise ValueError("unpaired Testudo close")
    record = _Record.model_validate_json(payload)
    return _saved(key, shadow, record), parent, data, record, shadow_origin


def resume(db, *, origin: str) -> Saved:
    with db.transaction():
        return _latest(db, origin)[0]


def _reconcile(tip, opened, shadow, market, source, previous):
    with localcontext() as ctx:
        ctx.prec = 64
        before = tip.account
        cash, positions = before.cash, before.positions.copy()
        quotes = {sid: quote.raw_open for sid, quote in market.quotes.items()}
        quotes[BILL] = source.bill_open
        opening = cash + sum(q * quotes[k] for k, q in positions.items())
        accrued = before.receivable + source.bill_per_share * positions.get(BILL, 0)
        accrued += sum(e.per_share * positions.get(e.security_id, 0) for e in market.events)
        for f in opened.fills:
            factor = SHADOW_ENTRY_FACTOR if f.shares > 0 else SHADOW_SALE_FACTOR
            if (not f.shares or quotes.get(f.security_id) != f.price
                    or f.fee != f.price * f.shares * (factor - 1)):
                raise ValueError("simulated fill does not reconcile")
            cash -= f.price * f.shares + f.fee
            positions[f.security_id] = positions.get(f.security_id, Decimal(0)) + f.shares
            if cash < 0 or positions[f.security_id] < 0:
                raise ValueError("simulated funding does not reconcile")
        after = opened.account
        state = tip.shadow.state
        book = state.portfolio.book
        prices = {lot.security_id: previous.securities[lot.security_id].raw_close
                  for lot in (*book.holdings, *book.entries)} | {BILL: tip.bill_close}
        nav = book.cash + sum(c.amount for c in book.claims)
        nav += sum(lot.shares * prices[lot.security_id] for lot in book.holdings)
        changes, carry, _ = fills._proposals(state, before, prices, nav, quotes, market)
        required = {lot.security_id for lot in shadow.state.portfolio.book.holdings} if state.decision.target else set()
        if state.decision.target < 1:
            required.add(BILL)
        for sid in required:
            if not positions.get(sid):
                carry.setdefault(sid, Decimal(0))
        fees = sum(f.fee for f in opened.fills)
        if (cash != after.cash or {k: v for k, v in positions.items() if v} != after.positions
                or after.carry != carry or [(f.security_id, f.shares) for f in opened.fills] != [
                    (sid, qty) for sid, qty in changes if qty]
                or after.exposure != tip.shadow.state.decision.target or after.receivable != accrued
                or opening - fees != opened.equity_open or fees != opened.fees):
            raise ValueError("simulated opening does not reconcile")
        fills._scope(shadow.state.portfolio.book, after)
        equity = cash
        for sid, quantity in after.positions.items():
            row = market.securities.get(sid)
            price = source.bill_close if sid == BILL else row and row.raw_close
            if not price or price <= 0:
                raise ValueError("missing simulated close mark")
            equity += quantity * price
        return equity


def append(db, tape: bytes, *, origin: str, predecessor: str, bill_open: Decimal,
           bill_close: Decimal, bill_per_share: Decimal, evidence_sha256: str) -> Saved:
    """One call per consecutive session. Failure rolls back both journals."""
    source = _Source(evidence_sha256=evidence_sha256, bill_close=bill_close,
                     bill_open=bill_open, bill_per_share=bill_per_share)
    with db.transaction():
        tip, parent, data, record, shadow_origin = _latest(db, origin)
        if predecessor != tip.key:
            if parent and parent == predecessor and tape == data and source == record.source:
                return tip
            raise ValueError("stale or conflicting Testudo cycle")
        previous = record.seed_market or daily.Tape.model_validate_json(data).market
        market = daily.Tape.model_validate_json(tape).market
        if market.session != tip.shadow.state.decision.next_open:
            raise ValueError("require consecutive Testudo cycles")
        opened = fills.simulate(tip.shadow.state, previous, market, tip.account,
                                bill_close=tip.bill_close, bill_open=bill_open, bill_per_share=bill_per_share)
        current = daily.append(db, tape, origin=shadow_origin, predecessor=tip.shadow.key)
        equity = _reconcile(tip, opened, current, market, source, previous)
        return _insert(db, tip.key, current, _Record(source=source, seed_market=None, opening=opened,
                                                    equity_close=equity))
