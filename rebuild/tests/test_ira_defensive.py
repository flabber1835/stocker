"""Disposable stock reductions with posted proceeds, a frozen sale group and one BIL buy."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal as D, ROUND_HALF_EVEN
from hashlib import sha256
import json
from uuid import UUID

import psycopg
import pytest

from aegis_ira import broker, capital, checkpoint, dispatch, execution as ex, guard, guard_recovery, reentry
from aegis_ira import guard_journal as journal
from aegis_ira.guard_exercise import sample
from stocker_batch.postgres import canonical_json
import test_ira_mandate as mandate
from test_ira_capital import checkpoint_source
from test_ira_checkpoint import Objects, Pins
from test_ira_inventory import MS
from test_ira_reentry import observations
from test_ira_reentry_orders import _component
from test_ira_roundtrip import NAMES, POSTING, PRICE, READ, READ_COST, Rotation, STOCKS


class Defensive(Rotation):
    def __init__(self, db, disposable_databases, *, order_protocol=None, stock_return=None, paired_daily=None,
                 settled_entry=None):
        self.db, self.disposable_databases = db, disposable_databases
        self.stores = dict(objects=Objects(), pins=Pins())
        self.source = None
        _, base, _ = sample("formation")
        # Paired evidence requires disjoint account and asset identifiers.
        self.base = base.model_copy(update={"account": UUID(int=100001)})
        self.cash = D(125000)
        self.binding = ex.Binding(account=self.base.account, first=mandate.FIRST, capital=self.cash,
                                  compound=True, mandate="f"*64, reuse_posted=True, defensive_bill="posted-v1",
                                  stock_return=stock_return, order_protocol=order_protocol, paired_daily=paired_daily,
                                  settled_entry=settled_entry)
        ex.initialize(db, self.binding)
        self.positions, self.orders, self.calls = {}, {}, []

    def prepare(self, *args, **kwargs):
        inventory = super().prepare(*args, **kwargs)
        self.sale_fees = self.peer.fees
        return inventory

    def step(self, end):
        result = super().step(end)
        if result == "partial" and self.command.symbol == "BIL":
            self.first_fill = self.orders[broker.client_id(self.command)].copy()
        return result


@pytest.fixture
def defensive_account(disposable_database, disposable_databases, monkeypatch):
    monkeypatch.setattr(mandate, "NAMES", NAMES)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        yield Defensive(db, disposable_databases)


def _prepare(run, target="0.55", previous="1"):
    for i, exposure in enumerate((previous, target)):
        day = mandate.FIRST + timedelta(days=i)
        close = mandate.FIRST if i else date(2026, 12, 31)
        data, _ = mandate.model(close, day, 100, "ac"[i], "bd"[i])
        data["portfolio"]["book"]["cash"] = "0"
        data.update(nav="20000", target=exposure)
        if exposure == "0":
            data["assets"] = data["assets"][-1:]
        run.prepare(data, D(previous) if i else None)
        if not i:
            assert run.plan.defensive_bill is None
            run.stage("buy", 20 if previous == "1" else 21)
    assert run.plan.defensive_bill == "posted-v1"
    sales = run.claim()
    assert len(sales) == 20 and {c.symbol for c in sales} == STOCKS
    assert all(c.side == "sell" for c in sales)
    assert {c.asset: c.size for c in sales} == {l.asset: l.sell for l in run.plan.lines if l.sell}
    assert ex.lookup(run.db, run.binding, run.plan) == sales
    return sales


def _sale(run, cmd, price, fee):
    run.command = cmd
    key = run.order_id(cmd.asset)
    if fee is None:
        del run.sale_fees[key]
    else:
        run.sale_fees[key] = fee
    delay = timedelta(seconds=3)
    start = run.pacer.reserve(max(run.now, run.earliest - READ), READ_COST + 3, READ + delay + POSTING)
    run.now = start + READ
    end = run.now + delay + POSTING
    assert run.step(end) == "pending"
    run.now += delay
    run.orders[broker.client_id(cmd)].update(status="filled", filled_qty=format(cmd.size, "f"),
                                             filled_avg_price=str(price), filled_at=run.now.isoformat())
    if fee is None:
        assert run.step(end) == "unknown"
        return
    assert run.step(end) == "filled"
    gross = (cmd.size * price).quantize(D(".01"), rounding=ROUND_HALF_EVEN)
    run.sales.append(guard.Sale(asset=cmd.asset, broker=key, quantity=cmd.size,
                                gross=gross, fee=fee, filled=run.now))
    run.positions[cmd.symbol] -= cmd.size
    if not run.positions[cmd.symbol]:
        del run.positions[cmd.symbol]
    run.earliest = run.now + timedelta(milliseconds=10409)
    run.now = end
    run.cash += gross - fee
    run.power += gross - fee


def _confirm(run):
    run.now = run.pacer.reserve(run.now, READ_COST, READ) + READ
    assert run.step(run.cutoff) == "confirmed"


def _confirmed_sales(run, *, target="0.55", previous="1", price=D(98), fee=D(0)):
    sales = _prepare(run, target, previous)
    sealed = guard.fingerprint(run.plan)
    for cmd in sales:
        _sale(run, cmd, price, fee)
    assert run.positions == {l.symbol: l.start - l.sell for l in run.plan.lines if l.start > l.sell}
    _confirm(run)
    assert ex.lookup(run.db, run.binding, run.plan) == sales
    assert guard.fingerprint(run.plan) == sealed
    return sales


def claim_bill(run, **kwargs):
    """Return the original sales and the committed, never-attempted BIL command."""
    sales = _confirmed_sales(run, **kwargs)
    sealed = guard.fingerprint(run.plan)
    buy, = run.claim()
    assert guard.fingerprint(run.plan) == sealed
    assert buy.side == "buy" and buy.symbol == "BIL"
    assert buy.size == min(run.cash, run.plan.lines[-1].buy) - 1
    assert ex.status(run.db, run.binding, buy) == "ready"
    run.command = buy
    return sales, buy


def _finish(run, buy):
    quantity = run.fill(buy)
    assert quantity * PRICE == buy.size
    run.positions["BIL"] = run.positions.get("BIL", D(0)) + quantity
    run.cash -= buy.size
    run.power = run.cash
    run.settled = max(D(0), run.settled - buy.size)
    run.now += POSTING
    _confirm(run)
    assert run.cash >= 1 and run.now < run.cutoff
    assert ex.previous(run.db, run.binding) == run.plan and ex.halted(run.db, run.binding) is None


@contextmanager
def _cold(run):
    image = ex.capture(run.db, run.binding)
    with psycopg.connect(run.disposable_databases(), autocommit=True) as cold:
        ex.initialize(cold, run.binding)
        anchor = checkpoint.publish(run.db, cold, run.binding, run.market,
                                    expected=run.source.expected, **run.stores)
        assert ex.capture(cold, run.binding) == image
        yield cold, checkpoint_source(run.market, anchor, run.stores, bill=run.bill)
        assert ex.capture(cold, run.binding) == image


def test_reduced_bill_split_fill_matches_paired_history_on_cold_restore(defensive_account):
    run = defensive_account
    sales, buy = claim_bill(run)
    assert buy.size == D("55124.40") and run.plan.lines[-1].buy == 56250
    _finish(run, buy)
    assert run.cash == 1 and run.calls.count("POST") == 41
    commands = sales + (buy,)
    orders = [run.orders[broker.client_id(c)] for c in commands]
    positions = {(c.asset, c.symbol): run.positions[c.symbol] for c in commands}
    pair = observations(run.plan, orders, positions, format(run.cash, ".2f"))
    incomplete = deepcopy(pair)
    first, last = run.first_fill, orders[-1]
    assert first["id"] == last["id"]
    left = D(last["filled_qty"]) - D(first["filled_qty"])
    for batch in (pair.first, pair.second):
        rows = next(r.body.rows for r in batch.replies if r.kind == "activities")
        rows[-1:] = [_component(last, "bill1", first["filled_qty"], "100", left, first["filled_at"]),
                     _component(last, "bill2", str(left), "100", 0, last["filled_at"])]
    calls = run.calls.copy()
    with _cold(run) as (cold, source):
        assert ex.lookup(cold, run.binding, run.plan) == commands

        def compare(reading):
            t = reading.window.start
            clock = iter((t, t + 1500*MS, t + 1700*MS)).__next__
            return reentry.compare_restore(cold, run.binding, run.plan, source, lambda: reading, clock)

        assert compare(pair) == "matched_held"
        assert compare(incomplete) == "held"
        for sweep in (pair.first_orders, pair.second_orders):
            sweep.rows[-1]["notional"] = "55124.41"
        assert compare(pair) == "held"
    assert run.calls == calls


@pytest.mark.parametrize("previous,target,price,fee", [
    ("1", "0", 95, "0"), ("0.55", "0", 98, "0"), ("1", "0.55", 100, ".01"), ("1", "0.55", 102, "0"),
])
def test_cash_ceiling_after_fixed_sales(defensive_account, previous, target, price, fee):
    run = defensive_account
    sales, buy = claim_bill(run, previous=previous, target=target, price=D(price), fee=D(fee))
    bill = run.plan.lines[-1]
    assert (bill.start > 0) == (previous == "0.55")
    if price > 100:
        assert buy.size == bill.buy - 1 and run.cash > bill.buy
    else:
        assert buy.size < bill.buy - 1
    if fee != "0":
        assert buy.size == D("56248.80")  # $56,250 less 20 one-cent fees and the $1 allowance.
    _finish(run, buy)
    assert run.positions["BIL"] == bill.start + buy.size / PRICE
    assert (run.cash > 1) == (price > 100)
    assert set(run.positions) == ({"BIL"} if target == "0" else STOCKS | {"BIL"})
    with _cold(run) as (cold, _):
        assert ex.lookup(cold, run.binding, run.plan) == sales + (buy,)


@pytest.mark.parametrize("fault", ["cash", "permission", "unknown"])
def test_defensive_sale_interruption_never_creates_bill(defensive_account, fault):
    run = defensive_account
    sales = _prepare(run)
    _sale(run, sales[0], D(98), None if fault == "unknown" else D(0))
    if fault == "unknown":
        assert ex.status(run.db, run.binding, sales[0]) == "unknown"
    else:
        if fault == "cash":
            run.cash -= D(".01")
        run.command = sales[1]
        run.now = run.pacer.reserve(run.earliest, READ_COST + 1, READ) + READ
        permit = run.permit if fault == "cash" else None
        assert dispatch.step(run.db, run.binding, run.plan, run.peer, run.evidence, lambda: run.now,
                             eligible=permit, send_before=run.cutoff) == "held"
        assert ex.halted(run.db, run.binding)
    assert run.calls.count("POST") == 21
    with _cold(run) as (cold, _):
        assert ex.lookup(cold, run.binding, run.plan) == sales
        assert ex.status(cold, run.binding, sales[1]) == "ready"
        if fault == "unknown":
            assert ex.status(cold, run.binding, sales[0]) == "unknown"


def test_transfer_between_legs_preserves_confirmed_sales_only(defensive_account):
    r = defensive_account
    sales = _confirmed_sales(r)
    now = r.now
    evidence = r.evidence()
    pending = evidence.model_copy(update=dict(pending_transfer=True))
    assert dispatch.begin(r.db, r.binding, r.plan, pending, now, eligible=r.permit()) is None
    with pytest.raises(ValueError):
        dispatch.begin(r.db, r.binding, r.plan, evidence, now, eligible=r.permit())
    with _cold(r) as (cold, _):
        for db in r.db, cold:
            assert ex.halted(db, r.binding) == "transfer_review"
            assert ex.lookup(db, r.binding, r.plan) == sales
            assert ex.previous(db, r.binding) == r.plan
    assert r.calls.count("POST") == 40


def test_posted_bill_requires_the_original_decision_limits():
    # A $5 existing commitment leaves exactly $10,000 of starting capital.
    base, reading, now = sample("formation")
    stock, bill = base.lines
    stock = stock.model_copy(update=dict(start=D(100), raw_close=D(100), sell=D(45), buy=D(0)))
    plan = base.model_copy(update=dict(lines=(stock, bill), cash=D(5), power=D(5), settled=D(5),
                                       commitments=D(5), defensive_bill="posted-v1"))
    sale = guard.Sale(asset=stock.asset, broker=UUID(int=200), quantity=D(45),
                      gross=D(4410), fee=D(".01"), filled=now)

    def decision(p, receipt=sale):
        inventory = tuple(q.model_copy(update=dict(position=l.start - l.sell if receipt else l.start))
                          for q, l in zip(reading.inventory, p.lines, strict=True))
        net = receipt.gross - receipt.fee if receipt else 0
        e = reading.model_copy(update=dict(plan_hash=guard.fingerprint(p), cash=p.cash + net, power=p.power + net,
                                           inventory=inventory, commitments=p.commitments, settled=p.settled,
                                           sales=(receipt,) if receipt else ()))
        return guard.evaluate(p, e, now)

    assert decision(plan, None).stage == "sell"
    assert decision(plan).stage == "buy"
    assert guard.purchase_budgets(plan, D("4409.99")) == {"BIL": D("4409.99")}
    assert guard.purchase_budgets(plan, D(4700)) == {"BIL": D(4500)}
    assert decision(plan.model_copy(update=dict(defensive_bill=None))).stage == "hold"
    assert decision(plan.model_copy(update=dict(reuse_posted=False))).stage == "hold"
    assert decision(plan.model_copy(update=dict(exposure=D(0)))).reason == "capital"
    assert decision(plan.model_copy(update=dict(exposure=D("0.56")))).reason == "direction"
    over = bill.model_copy(update=dict(buy=D("4500.01")))
    assert decision(plan.model_copy(update=dict(lines=(stock, over)))).reason == "capital"
    short = stock.model_copy(update=dict(sell=D("44.999999999")))
    assert decision(plan.model_copy(update=dict(lines=(short, bill))), None).reason == "capital"
    assert decision(plan, sale.model_copy(update=dict(gross=D("2.00")))).stage == "hold"
    assert decision(plan, sale.model_copy(update=dict(gross=D("2.01")))).stage == "buy"
    digest = guard.fingerprint(plan)
    principal, = journal._intents(plan, digest, "buy", sales=(sale,))
    assert principal.size == D("4408.99")
    other = sale.model_copy(update=dict(fee=D(".02")))
    smaller, = journal._intents(plan, digest, "buy", sales=(other,))
    assert smaller.size == principal.size - D(".01") and smaller.request != principal.request
    assert broker.client_id(smaller) == broker.client_id(principal)
    for invalid in ((), (sale, sale), (sale.model_copy(update=dict(quantity=D("44.999999999"))),)):
        with pytest.raises(ValueError):
            tuple(journal._intents(plan, digest, "buy", sales=invalid))


def test_version_is_bound_to_the_mandate_and_a_decrease(defensive_account):
    r = defensive_account
    _prepare(r)
    plan = r.plan
    legacy = r.binding.model_copy(update=dict(defensive_bill=None))
    with pytest.raises(ValueError):
        capital.verify(legacy, plan)
    assert "defensive_bill" not in legacy.model_dump(mode="json")
    assert capital.bill_policy(r.binding, plan, plan) is None
    assert capital.bill_policy(r.binding, plan.model_copy(update=dict(exposure=D(1))), plan) == "posted-v1"
    assert not guard.defensive_shape(plan.model_copy(update=dict(lines=plan.lines[:-1])))
    with pytest.raises(ValueError):
        ex.lookup(r.db, legacy, plan)
    assert r.calls.count("POST") == 20
    # Removing the surrounding compound mandate must not turn the same
    # journal into a valid standalone exercise.
    image = json.loads(ex.capture(r.db, r.binding))
    raw = canonical_json(image["history"])
    with psycopg.connect(r.disposable_databases(), autocommit=True) as db:
        journal.initialize(db)
        with pytest.raises(ValueError):
            guard_recovery.restore(db, r.binding.account, raw, sha256(raw).hexdigest())
        assert not db.execute("SELECT 1 FROM roth_sim.openings").fetchone()
    # Even an internally re-sealed archive cannot silently drop the mandate.
    image["binding"].pop("defensive_bill")
    altered = canonical_json(image)
    with psycopg.connect(r.disposable_databases(), autocommit=True) as db:
        ex.initialize(db, legacy)
        before = ex.capture(db, legacy)
        with pytest.raises(ValueError):
            ex.restore(db, legacy, altered, sha256(altered).hexdigest())
        assert ex.capture(db, legacy) == before
        assert not db.execute("SELECT 1 FROM roth_execution.fence").fetchone()


def test_standalone_journal_cannot_opt_into_posted_bill(disposable_database):
    from test_ira_guard_journal import _held_next, _purchase

    with psycopg.connect(disposable_database, autocommit=True) as db:
        journal.initialize(db)
        initial, evidence, now = sample("formation")
        for uid, leg in enumerate(journal.claim(db, initial, evidence, now), 201):
            assert journal.reconcile(db, leg, "filled", **_purchase(leg, now, uid)) == "filled"
        plan, e, issued = _held_next()
        stock, bill = plan.lines
        lines = (stock.model_copy(update=dict(sell=stock.start)), bill.model_copy(update=dict(buy=D(1100))))
        plan = plan.model_copy(update=dict(exposure=D(0), commitments=D(0), lines=lines,
                                           defensive_bill="posted-v1"))
        e = e.model_copy(update=dict(plan_hash=guard.fingerprint(plan)))
        assert guard.evaluate(plan, e, issued).stage == "sell"
        with pytest.raises(ValueError):
            journal.claim(db, plan, e, issued)
        assert db.execute("SELECT count(*) FROM roth_sim.openings").fetchone() == (1,)


def test_next_close_carries_actual_cash_and_shares_without_chasing_weight(defensive_account):
    r = defensive_account
    _, buy = claim_bill(r)
    _finish(r, buy)
    before = r.calls.copy()
    marked = sum(q * 102 for symbol, q in r.positions.items() if symbol != "BIL")
    data, _ = mandate.model(r.plan.opening, r.plan.opening + timedelta(days=1), 102, "e", "f")
    data["portfolio"]["book"]["cash"] = "0"
    data.update(nav="20400", target="0.55")
    r.prepare(data, D("0.55"))
    assert r.plan.capital == marked + buy.size + r.cash and r.cash == 1
    assert marked > r.plan.exposure * r.plan.capital
    assert r.plan.defensive_bill is None and not any(l.sell or l.buy for l in r.plan.lines)
    assert r.claim() == ()
    r.now += READ
    assert r.step(r.cutoff) == "confirmed" and r.calls == before
    with _cold(r) as (cold, _):
        assert ex.previous(cold, r.binding) == r.plan
        assert ex.lookup(cold, r.binding, r.plan) == ()
