"""Three disposable Roth openings using the PAPER completion intervals and simulated postings."""
from datetime import date, timedelta
from decimal import Decimal as D
import json
from uuid import UUID

import psycopg
import pytest

from aegis_ira import broker, dispatch, execution as ex, guard, pacing, transition
from aegis_ira.guard_exercise import sample
from aegis_timing import EMPIRICAL
from stocker_batch import aegis_paper, rc1_posted
from stocker_batch.postgres import canonical_json
import test_ira_mandate as mandate


NAMES = tuple("ABCDEFGHIJKLMNOPQRST")
STOCKS = {sid * 3 for sid in NAMES}
PRICE = D(100)
READ = timedelta(milliseconds=1500)
READ_COST = pacing.read_cost(assets=21, pages=1, bulk=True)
POSTING = timedelta(seconds=4)


class Rotation:
    """One account and durable ledger. The wire and normalized evidence are entirely synthetic."""

    def __init__(self, db):
        self.db = db
        _, self.base, _ = sample("formation")
        self.cash = D(125000)
        self.binding = ex.Binding(account=self.base.account, first=mandate.FIRST, capital=self.cash,
                                  compound=True, mandate="f"*64, reuse_posted=True)
        ex.initialize(db, self.binding)
        self.positions, self.orders = {}, {}
        self.calls = []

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
        owned = tuple(transition.Position(asset=UUID(m["asset_id"]), symbol=m["symbol"], security=sid,
                                          quantity=self.positions[m["symbol"]])
                      for sid, m in data["marks"].items() if m["symbol"] in self.positions)
        assert len(owned) == len(self.positions)
        self.power = self.settled = self.cash  # Independent overnight settlement assumption.
        inv = transition.Inventory(account=self.binding.account, cash=self.cash, power=self.power,
                                   settled=self.settled, commitments=D(0), positions=owned,
                                   previous_exposure=(None, D(1), D(0))[index], as_of=close, reconciled=True)
        self.plan = transition.bound(self.db, self.binding, data, inv)
        assert self.plan.capital == self.binding.capital and self.plan.opening == day
        self.start, self.cutoff = guard.opening_window(close, day)
        self.now = self.start
        self.last_fill = None
        self.earliest = self.now + timedelta(milliseconds=65344)
        self.pacer = pacing.Pacer(close, day)
        self.sales, self.count = [], 0
        fees = {self.order_id(line.asset): D(0) for line in self.plan.lines if line.sell and not missing_fee}
        self.peer = broker.synthetic(self.binding.account, self.wire, fees=fees)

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
        self.now = self.pacer.reserve(self.now, READ_COST, READ) + READ
        return dispatch.begin(self.db, self.binding, self.plan, self.evidence(), self.now, eligible=self.permit())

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
        assert self.step(end) == "pending"
        row = self.orders[broker.client_id(cmd)]
        qty = cmd.size if cmd.side == "sell" else cmd.size / PRICE
        self.now += delay / 2
        row.update(status="partially_filled", filled_qty=format(qty / 2, "f"),
                   filled_avg_price="100", filled_at=self.now.isoformat())
        assert self.step(end) == ("pending" if missing_fee else "partial")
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
def account(disposable_database, monkeypatch):
    monkeypatch.setattr(mandate, "NAMES", NAMES)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        yield Rotation(db)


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


def test_exact_formation_cannot_claim_twenty_buys_without_rounding_reserve(account):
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


def test_exact_return_blocks_before_selling_bill(defensive):
    defensive.opening(2, exact=True)
    assert sum(line.buy for line in defensive.plan.lines) == defensive.binding.capital
    assert guard.evaluate(defensive.plan, defensive.evidence(), defensive.now).reason == "funding"
    assert defensive.claim() is None
    assert ex.halted(defensive.db, defensive.binding) == "proceeds_review"
    assert set(defensive.positions) == {"BIL"} and len(defensive.orders) == 41
