"""Three disposable Roth openings using the PAPER completion intervals and simulated postings."""
from datetime import date, timedelta
from decimal import Decimal as D
import json
from uuid import UUID

import psycopg
import pytest

from aegis_ira import broker, checkpoint, dispatch, execution as ex, guard, pacing, transition, vault
from aegis_ira.guard_exercise import sample
from aegis_timing import EMPIRICAL
from stocker_batch import aegis_paper, rc1_posted
from stocker_batch.postgres import canonical_json
import test_ira_mandate as mandate
from test_ira_capital import checkpoint_source
from test_ira_checkpoint import Objects, Pins


NAMES = tuple("ABCDEFGHIJKLMNOPQRST")
STOCKS = {sid * 3 for sid in NAMES}
PRICE = D(100)
READ = timedelta(milliseconds=1500)
READ_COST = pacing.read_cost(assets=21, pages=1, bulk=True)
POSTING = timedelta(seconds=4)


class Rotation:
    """One account and durable ledger. The wire and normalized evidence are entirely synthetic."""

    def __init__(self, db, disposable_databases, *, order_protocol=None):
        self.db = db
        self.disposable_databases = disposable_databases
        self.stores = dict(objects=Objects(), pins=Pins())
        self.source = None
        _, self.base, _ = sample("formation")
        self.cash = D(125000)
        self.binding = ex.Binding(account=self.base.account, first=mandate.FIRST, capital=self.cash,
                                  compound=True, mandate="f"*64, reuse_posted=True, order_protocol=order_protocol)
        ex.initialize(db, self.binding)
        self.positions, self.orders = {}, {}
        self.calls = []

    def _checkpoint(self):
        prior = self.source.expected if self.source else None
        with psycopg.connect(self.disposable_databases(), autocommit=True) as cold:
            ex.initialize(cold, self.binding)
            anchor = checkpoint.publish(self.db, cold, self.binding, self.market, expected=prior, **self.stores)
            assert ex.previous(cold, self.binding) == self.plan
        self.source = checkpoint_source(self.market, anchor, self.stores, bill=self.bill)

    def opening(self, index, *, exact=False, missing_fee=False):
        day = mandate.FIRST + timedelta(days=index)
        close = day - timedelta(days=1) if index else date(2026, 12, 31)
        data, _ = mandate.model(close, day, 100, "ace"[index], "bdf"[index])
        # The mandate fixture normally has 19 stock lots. Revalue all 20, with
        # either PAPER's fully invested book or $1,000 of unallocated shadow cash.
        data["portfolio"]["book"]["cash"] = "0" if exact else "1000"
        data["nav"] = "20000" if exact else "21000"
        data["target"] = "0" if index == 1 else "1"
        if index == 1:
            data["assets"] = data["assets"][-1:]
        self.prepare(data, (None, D(1), D(0))[index], missing_fee=missing_fee)
        assert self.plan.capital == self.binding.capital

    def prepare(self, data, previous_exposure, *, missing_fee=False):
        close, day = date.fromisoformat(data["close"]), date.fromisoformat(data["next"])
        if day != self.binding.first:
            self._checkpoint()
        self.market = vault.Market(close=close, lineage=data["lineage"], shared_sha256=data["shared_sha256"])
        self.bill = UUID(data["marks"]["BIL"]["asset_id"])
        owned = tuple(transition.Position(asset=UUID(m["asset_id"]), symbol=m["symbol"], security=sid,
                                          quantity=self.positions[m["symbol"]])
                      for sid, m in data["marks"].items() if m["symbol"] in self.positions)
        assert len(owned) == len(self.positions)
        self.power = self.settled = self.cash  # Independent overnight settlement assumption.
        inv = transition.Inventory(account=self.binding.account, cash=self.cash, power=self.power,
                                   settled=self.settled, commitments=D(0), positions=owned,
                                   previous_exposure=previous_exposure, as_of=close, reconciled=True)
        self.plan = transition.bound(self.db, self.binding, data, inv)
        assert self.plan.opening == day
        self.start, self.cutoff = guard.opening_window(close, day)
        self.now = self.start
        self.last_fill = None
        self.earliest = self.now + timedelta(milliseconds=65344)
        self.pacer = pacing.Pacer(close, day)
        self.sales, self.count = [], 0
        fees = {self.order_id(line.asset): D(0) for line in self.plan.lines if line.sell and not missing_fee}
        self.peer = broker.synthetic(self.binding.account, self.wire, fees=fees)
        return inv

    def order_id(self, asset):
        # Each asset is traded at most once per session.
        return UUID(int=self.plan.opening.toordinal() * 1000 + asset.int)

    def wire(self, method, path, body):
        self.calls.append(method)
        cmd = self.command
        key = broker.client_id(cmd)
        if method == "GET":
            assert body is None and path == "/v2/orders:by_client_order_id?client_order_id=" + key
            return (200, canonical_json(self.orders[key])) if key in self.orders else (404, b"{}")
        assert method == "POST" and path == "/v2/orders"
        row = json.loads(body)
        assert key not in self.orders and row["client_order_id"] == key
        assert row["symbol"] == cmd.symbol and row["side"] == cmd.side
        assert D(row["qty" if cmd.side == "sell" else "notional"]) == cmd.size
        row.update(id=str(self.order_id(cmd.asset)), asset_id=str(cmd.asset), asset_class="us_equity",
                   order_class="simple", status="accepted", filled_qty="0", filled_avg_price=None,
                   filled_at=None)
        self.orders[key] = row
        return 200, canonical_json(row)

    def evidence(self):
        held = tuple(guard.Holding(asset=line.asset, symbol=line.symbol, observed=self.now,
                                   eligible_fractional_us_equity=True,
                                   position=self.positions.get(line.symbol, D(0))) for line in self.plan.lines)
        return self.base.model_copy(update=dict(
            plan_hash=guard.fingerprint(self.plan), approved_cap=self.plan.capital, observed=self.now,
            lineage=self.plan.lineage, restored_lineage=self.plan.lineage, cash=self.cash,
            power=self.power, settled=self.settled, inventory=held, sales=tuple(self.sales)))

    def permit(self):
        return dispatch.Permission(account=self.binding.account, mandate=self.binding.mandate,
                                   plan_hash=guard.fingerprint(self.plan), observed=self.now, allowed=True)

    def claim(self):
        self.now = self.pacer.reserve(self.now, READ_COST, READ)

        def read():
            self.now += READ
            return self.evidence()

        if self.plan.opening == self.binding.first or self.sales:
            evidence = read()
            return dispatch.begin(self.db, self.binding, self.plan, evidence, self.now, eligible=self.permit())
        return dispatch.begin_next(self.db, self.binding, self.plan, read, lambda: self.now,
                                   checkpoint_source=self.source, eligible=self.permit)

    def step(self, end):
        return dispatch.step(self.db, self.binding, self.plan, self.peer, self.evidence, lambda: self.now,
                             eligible=self.permit, send_before=end)

    def fill(self, cmd, *, missing_fee=False):
        self.command = cmd
        delay = timedelta(seconds=EMPIRICAL[self.count % len(EMPIRICAL)])
        # Reserve a paired read, lookup, POST, two polls and the wait for posted funds.
        start = self.pacer.reserve(max(self.now, self.earliest - READ), READ_COST + 4, READ + delay + POSTING)
        self.now = start + READ
        if self.last_fill is None:
            assert self.now - self.start >= timedelta(milliseconds=65344)
        else:
            assert self.now - self.last_fill >= timedelta(milliseconds=10409)
        end = self.now + delay + POSTING
        before = len(self.calls)
        assert self.step(end) == "pending", (
            self.count, ex.halted(self.db, self.binding), ex.status(self.db, self.binding, cmd), self.calls[before:])
        row = self.orders[broker.client_id(cmd)]
        qty = cmd.size if cmd.side == "sell" else cmd.size / PRICE
        self.now += delay / 2
        row.update(status="partially_filled", filled_qty=format(qty / 2, "f"),
                   filled_avg_price="100", filled_at=self.now.isoformat())
        pending = missing_fee or self.binding.order_protocol == "simulated-daily-v1"
        assert self.step(end) == ("pending" if pending else "partial")
        self.now = end - POSTING
        row.update(status="filled", filled_qty=format(qty, "f"), filled_at=self.now.isoformat())
        assert self.step(end) == ("unknown" if missing_fee else "filled")
        assert self.calls[before:] == ["GET", "POST", "GET", "GET"]
        self.last_fill = self.now
        self.earliest = self.now + timedelta(milliseconds=10409)
        self.count += 1
        return qty

    def post(self, cmd, quantity, lag):
        gross = quantity * PRICE
        if cmd.side == "sell":
            assert self.positions.pop(cmd.symbol) == quantity
            self.sales.append(guard.Sale(asset=cmd.asset, broker=self.order_id(cmd.asset), quantity=quantity,
                                         gross=gross, fee=D(0), filled=self.now))
            new_cash = self.cash + gross
        else:
            assert cmd.symbol not in self.positions
            self.positions[cmd.symbol] = quantity
            self.settled = max(D(0), self.settled - gross)
            new_cash = self.cash - gross
        assert new_cash >= 0 and new_cash + PRICE * sum(self.positions.values()) == self.binding.capital
        self.now += timedelta(seconds=3)
        if lag != "cash":
            self.cash = new_cash
            assert self.cash != self.power
        self.now += timedelta(seconds=1)
        if lag != "power":
            self.power = new_cash

    def stage(self, side, size, *, lag=None):
        group = self.claim()
        assert len(group) == size and all(cmd.side == side for cmd in group)
        for cmd in group:
            self.post(cmd, self.fill(cmd), lag if cmd == group[-1] else None)
        self.now = self.pacer.reserve(self.now, READ_COST, READ) + READ
        assert self.step(self.cutoff) == ("held" if lag else "confirmed")
        return group

    def confirmed(self, symbols, count):
        assert self.now < self.cutoff and self.count == count and set(self.positions) == symbols
        # $125,000 × $1,000 / $21,000 floored to cents, less $1 headroom per buy.
        if symbols == STOCKS:
            assert self.positions == {s: D("59.5138") for s in STOCKS} and self.cash == D("5972.40")
        else:
            assert self.positions == {"BIL": D("1249.99")} and self.cash == D(1)
        assert self.cash == self.power and ex.halted(self.db, self.binding) is None
        assert ex.previous(self.db, self.binding) == self.plan


@pytest.fixture
def account(disposable_database, disposable_databases, monkeypatch):
    monkeypatch.setattr(mandate, "NAMES", NAMES)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        yield Rotation(db, disposable_databases)


@pytest.fixture
def invested(account):
    account.opening(0)
    account.stage("buy", 20)
    account.confirmed(STOCKS, 20)
    return account


@pytest.fixture
def defensive(invested):
    invested.opening(1)
    invested.stage("sell", 20)
    assert not invested.positions
    invested.stage("buy", 1)
    invested.confirmed({"BIL"}, 21)
    return invested


def test_rotation_cutoff_during_provisional_sale_leaves_no_identities(invested, monkeypatch):
    r = invested
    r.opening(1)
    # Isolate the UTC cutoff from actual CPU time at this one-microsecond boundary.
    monkeypatch.setattr(dispatch, "monotonic_ns", lambda: 0)
    cutoff = pacing.rotation_cutoff(r.plan)
    r.now = cutoff - timedelta(microseconds=1)
    ticks = iter((r.now, r.now, r.now, cutoff))
    prior = ex.capture(r.db, r.binding)
    calls = r.calls.copy()
    assert guard.evaluate(r.plan, r.evidence(), r.now).stage == "sell"
    with pytest.raises(ValueError):
        dispatch.begin_next(r.db, r.binding, r.plan, r.evidence, ticks.__next__,
                            checkpoint_source=r.source, eligible=r.permit)
    assert next(ticks, None) is None
    assert r.calls == calls and ex.capture(r.db, r.binding) == prior
    assert ex.halted(r.db, r.binding) is None
    commands = dispatch.begin_next(r.db, r.binding, r.plan, r.evidence, lambda: r.now,
                                   checkpoint_source=r.source, eligible=r.permit)
    assert len(commands) == 20 and r.calls == calls


def test_final_check_consumes_last_microsecond_before_rotation_cutoff(invested, monkeypatch):
    r = invested
    r.opening(1)
    sales = r.claim()
    r.command = sales[0]
    r.now = pacing.rotation_cutoff(r.plan, remaining_sales=len(sales)) - timedelta(microseconds=1)
    ticks = iter((0, 1))  # One nanosecond rounds up to one microsecond.
    monkeypatch.setattr(dispatch, "monotonic_ns", ticks.__next__)
    before = len(r.calls)
    assert r.step(r.cutoff) == "held"
    assert ex.halted(r.db, r.binding) == "rotation_capacity"
    assert r.calls[before:] == ["GET"]
    assert ex.status(r.db, r.binding, r.command) == "unknown"
    assert ex.status(r.db, r.binding, sales[1]) == "ready"


def test_twenty_stocks_to_bill_and_back_on_posted_funds(defensive):
    defensive.opening(2)
    defensive.stage("sell", 1)
    assert not defensive.positions
    defensive.stage("buy", 20)
    defensive.confirmed(STOCKS, 21)
    assert len(defensive.orders) == defensive.calls.count("POST") == 62


@pytest.mark.parametrize("lag", ["cash", "power"])
def test_last_sale_must_reach_both_balances_before_bill_purchase(invested, lag):
    invested.opening(1)
    sales = invested.stage("sell", 20, lag=lag)
    assert not invested.positions and ex.lookup(invested.db, invested.binding, invested.plan) == sales
    assert ex.halted(invested.db, invested.binding) == "stage_evidence"
    assert len(invested.orders) == 40


def test_bill_sale_without_fee_evidence_stays_unknown(defensive):
    defensive.opening(2, missing_fee=True)
    sale, = defensive.claim()
    assert sale.side == "sell" and sale.symbol == "BIL"
    defensive.fill(sale, missing_fee=True)
    assert ex.status(defensive.db, defensive.binding, sale) == "unknown"
    assert ex.lookup(defensive.db, defensive.binding, defensive.plan) == (sale,)
    assert len(defensive.orders) == 42


def test_exact_formation_cannot_claim_twenty_buys_without_rounding_reserve(account, monkeypatch):
    # Simulate an old planner. The separate dispatch check must still refuse it.
    monkeypatch.setattr(transition, "_reserve_rounding", lambda allocation, *_: allocation)
    account.opening(0, exact=True)
    buys = {line.symbol: line.buy for line in account.plan.lines}
    assert list(buys) == [sid * 3 for sid in NAMES] and set(buys.values()) == {D(6250)}
    assert sum(buys.values()) == account.cash
    assets = {line.symbol: str(line.asset) for line in account.plan.lines}
    paper = dict(aegis_series="a" * 64, aegis_paper="formation/1", entry_slots={},
                 account=dict(assets=assets), ownership={
                     sid * 3: dict(security_id=sid, asset_id=assets[sid * 3]) for sid in NAMES
                 }, legs=[dict(symbol=s, notional=str(v)) for s, v in buys.items()])
    aegis_paper._rounding(paper, account.cash, account.power)
    assert paper["aegis_rounding"] == "gross/1"
    assert rc1_posted.rounding_buffer(buys, account.cash) == D("0.10")
    rows = rc1_posted._decisions(paper, buys, account.cash, account.power)
    assert [r["symbol"] for r in rows] == list(buys)
    assert [(r["status"], D(r["notional"])) for r in rows] == [
        *[("funded", D(6249))] * 19, ("clipped", D("6248.90"))]

    assert guard.evaluate(account.plan, account.evidence(), account.now).reason == "funding"
    with pytest.raises(ValueError, match="Held Roth rehearsal blocked"):
        account.claim()
    assert ex.previous(account.db, account.binding) is None and not account.calls


def test_exact_return_blocks_before_selling_bill(defensive, monkeypatch):
    monkeypatch.setattr(transition, "_reserve_rounding", lambda allocation, *_: allocation)
    defensive.opening(2, exact=True)
    assert sum(line.buy for line in defensive.plan.lines) == defensive.binding.capital
    assert guard.evaluate(defensive.plan, defensive.evidence(), defensive.now).reason == "funding"
    assert defensive.claim() is None
    assert ex.halted(defensive.db, defensive.binding) == "proceeds_review"
    assert set(defensive.positions) == {"BIL"} and len(defensive.orders) == 41


def _exact_budget(run):
    gross = {line.symbol: line.buy for line in run.plan.lines if line.buy}
    assert list(gross) == sorted(STOCKS)
    assert list(gross.values()) == [D(6250)] * 19 + [D("6249.90")]
    assert sum(gross.values()) + rc1_posted.rounding_buffer(gross, run.binding.capital) == D(125000)
    return guard.fingerprint(run.plan)


def _exact_purchases(run, sealed):
    buys = run.stage("buy", 20)
    assert [cmd.symbol for cmd in buys] == sorted(STOCKS)
    assert [cmd.size for cmd in buys] == [D(6249)] * 19 + [D("6248.90")]
    assert run.positions == {s: D("62.489") if s == "TTT" else D("62.49") for s in STOCKS}
    assert run.cash == run.power == D("20.10") and run.now < run.cutoff
    assert ex.halted(run.db, run.binding) is None and ex.previous(run.db, run.binding) == run.plan
    assert guard.fingerprint(run.plan) == sealed


@pytest.fixture
def exact_return(account):
    r = account
    r.opening(0, exact=True)
    _exact_purchases(r, _exact_budget(r))
    r.opening(1, exact=True)
    assert [(line.symbol, line.buy) for line in r.plan.lines if line.buy] == [("BIL", D(125000))]
    r.stage("sell", 20)
    assert not r.positions and r.cash == r.power == D(125000)
    r.stage("buy", 1)
    r.confirmed({"BIL"}, 21)
    r.opening(2, exact=True)
    assert r.cash == r.power == r.settled == D(1)
    assert len(r.orders) == r.calls.count("POST") == 41
    return r, _exact_budget(r)


def test_exact_basket_rotates_to_bill_and_back_without_resizing_orders(exact_return):
    r, sealed = exact_return
    sale, = r.stage("sell", 1)
    assert (sale.symbol, sale.size) == ("BIL", D("1249.99"))
    assert r.cash == r.power == D(125000) and r.settled == D(1) and not r.positions
    _exact_purchases(r, sealed)
    assert len(r.orders) == r.calls.count("POST") == 62


def test_exact_return_needs_permission_before_selling_bill(exact_return):
    r, sealed = exact_return
    assert guard.evaluate(r.plan, r.evidence(), r.now).stage == "sell"
    assert dispatch.begin_next(r.db, r.binding, r.plan, r.evidence, lambda: r.now,
                               checkpoint_source=r.source, eligible=None) is None
    assert ex.halted(r.db, r.binding) == "proceeds_review"
    assert r.positions == {"BIL": D("1249.99")} and guard.fingerprint(r.plan) == sealed
    assert len(r.orders) == r.calls.count("POST") == 41


def test_exact_return_needs_posted_power_even_if_cash_covers_the_basket(exact_return):
    r, sealed = exact_return
    sales = r.stage("sell", 1, lag="power")
    assert r.cash == D(125000) and r.power == D(1) and not r.positions
    assert ex.halted(r.db, r.binding) == "stage_evidence"
    assert ex.lookup(r.db, r.binding, r.plan) == sales and guard.fingerprint(r.plan) == sealed
    assert len(r.orders) == r.calls.count("POST") == 42


def test_one_cent_worse_bill_sale_cannot_trim_the_last_stock_again(exact_return):
    r, sealed = exact_return
    sale, = r.claim()
    assert (sale.side, sale.symbol, sale.size) == ("sell", "BIL", D("1249.99"))
    r.command = sale
    delay = timedelta(seconds=EMPIRICAL[0])
    r.now = r.pacer.reserve(r.earliest - READ, READ_COST + 3, READ + delay + POSTING) + READ
    assert r.step(r.cutoff) == "pending"
    r.now += delay
    # 1249.99 × 99.999992 = 124998.99000008. Cash still covers every
    # gross budget, but only nine cents of the required ten remain.
    r.orders[broker.client_id(sale)].update(status="filled", filled_qty="1249.99",
        filled_avg_price="99.999992", filled_at=r.now.isoformat())
    assert r.step(r.cutoff) == "filled"
    r.sales.append(guard.Sale(asset=sale.asset, broker=r.order_id(sale.asset),
        quantity=sale.size, gross=D("124998.99"), fee=D(0), filled=r.now))
    assert r.positions.pop("BIL") == sale.size
    r.now += POSTING
    r.cash = r.power = D("124999.99")
    r.now = r.pacer.reserve(r.now, READ_COST, READ) + READ
    assert r.step(r.cutoff) == "confirmed"
    assert r.cash - sum(line.buy for line in r.plan.lines) == D("0.09")
    assert guard.evaluate(r.plan, r.evidence(), r.now).reason == "funding"
    assert r.claim() is None and ex.halted(r.db, r.binding) == "proceeds_review"
    assert guard.fingerprint(r.plan) == sealed and ex.lookup(r.db, r.binding, r.plan) == (sale,)
    assert len(r.orders) == r.calls.count("POST") == 42
