"""An invested synthetic account returns from BIL under a sealed stock decision."""
from datetime import timedelta
from decimal import Decimal as D, ROUND_HALF_EVEN

import psycopg
import pytest

from aegis_ira import broker, daily_fees as fees, dispatch, execution as ex, guard, order_wire as wire
import test_ira_daily_fees as daily
from test_ira_execution import replay
from test_ira_roundtrip import NAMES, POSTING, PRICE, READ, READ_COST, STOCKS, mandate


class Full(daily.Day):
    def prepare(self, data, *args, **kwargs):
        data["portfolio"]["book"]["cash"] = "0"
        data["nav"] = "20000"
        return super().prepare(data, *args, **kwargs)

    def wire(self, method, path, body):
        # The split-fill fixture defaults to $100. Quote only the BIL exit
        # at the synthetic execution price, leaving every close untouched.
        if self.command.symbol == "BIL" and self.command.side == "sell":
            row = self.orders.get(broker.client_id(self.command))
            if row and row["filled_avg_price"] is not None:
                row["filled_avg_price"] = str(daily.PRICE)
        return super().wire(method, path, body)

    def post(self, cmd, quantity, lag):
        held = self.positions.get(cmd.symbol, D(0))
        if cmd.side == "sell" and cmd.symbol == "BIL" and quantity < held:
            gross = (quantity * daily.PRICE).quantize(D(".01"), rounding=ROUND_HALF_EVEN)
            self.sales.append(guard.Sale(asset=cmd.asset, broker=self.order_id(cmd.asset), quantity=quantity,
                                        gross=gross, fee=self.increment, filled=self.now))
            self.cash += gross - self.increment
            self.power = self.cash
            self.positions["BIL"] -= quantity
            self.now += POSTING
        else:
            super().post(cmd, quantity, lag)
            if cmd.side == "buy":
                self.positions[cmd.symbol] += held


@pytest.fixture
def account(disposable_database, disposable_databases, monkeypatch):
    monkeypatch.setattr(mandate, "NAMES", NAMES)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        yield Full(db, disposable_databases, order_protocol=fees.PROTOCOL, stock_return="proportional-v1")


@pytest.fixture
def returning(account):
    r = account
    r.load(0)
    assert r.plan.stock_return is None
    r.stage("buy", 20)
    assert r.cash == D("20.09") and set(r.positions) == STOCKS
    r.load(1)
    assert r.plan.stock_return is None and r.plan.defensive_bill == "posted-v1"
    r.stage("sell", 20)
    r.stage("buy", 1)
    assert r.positions == {"BIL": D("1249.964")} and r.cash == 1
    r.load(2)
    assert r.plan.stock_return == "proportional-v1" and r.plan.defensive_bill is None
    assert r.plan.capital == D("124997.40")
    assert [line.buy for line in r.plan.lines if line.buy] == [D("6249.87")] * 19 + [D("6249.77")]
    assert r.calls.count("POST") == len(r.orders) == 41
    return r


@pytest.mark.parametrize("price,sec,principals,residual", [
    # At unchanged marks the $2.59 fee alone breaks the original basket.
    (100, "2.58", ["6248.74"] * 19 + ["6248.65"], "20.10"),
    (95, "2.45", ["5936.26"] * 11 + ["5936.25"] * 8 + ["5936.16"], "20.10"),
    (105, "2.71", ["6248.87"] * 19 + ["6248.77"], "6267.20"),
])
def test_full_stock_return_has_no_funding_gap(returning, monkeypatch, price, sec, principals, residual):
    r = returning
    sealed = guard.fingerprint(r.plan)
    with monkeypatch.context() as patch:
        patch.setattr(daily, "PRICE", D(price))
        sale, = r.stage("sell", 1)
    assert sale.symbol == "BIL" and sale.size == D("1249.964") and not r.positions
    assert r.charges == {"SEC": D(sec), "CAT": D(".01")}
    posted = 1 + sale.size * price - D(sec) - D(".01")
    assert r.cash == r.power == posted and r.settled == 1
    buys = r.stage("buy", 20)
    assert [b.symbol for b in buys] == sorted(STOCKS)
    assert [b.size for b in buys] == list(map(D, principals))
    assert r.positions == {b.symbol: b.size / PRICE for b in buys}
    assert sum(b.size for b in buys) + 20 + D(".10") == min(posted, r.plan.capital)
    assert r.charges == {"SEC": D(sec), "CAT": D(".01")} and r.cash == r.power == D(residual)
    assert r.calls.count("POST") == len(r.orders) == 62 and r.now < r.cutoff
    assert guard.fingerprint(r.plan) == sealed and ex.previous(r.db, r.binding) == r.plan
    assert ex.lookup(r.db, r.binding, r.plan) == (sale, *buys) and ex.halted(r.db, r.binding) is None
    r._checkpoint()


@pytest.mark.parametrize("price", [100, 105])
def test_return_to_55_preserves_exact_bill_remainder(account, monkeypatch, price):
    r = account
    targets = ("0", "0.55")
    r.load(0, targets)
    r.stage("buy", 1)
    r.load(1, targets)
    assert r.plan.stock_return == "proportional-v1"
    with monkeypatch.context() as patch:
        patch.setattr(daily, "PRICE", D(price))
        sale, = r.stage("sell", 1)
    assert sale.symbol == "BIL" and sale.size == D("687.490045")
    retained = D("562.499955")
    assert r.positions == {"BIL": retained}
    limit = min(r.plan.capital, r.cash + retained * PRICE)
    if price == 100:
        assert retained * PRICE > limit * D(".45")
        assert r.claim() is None and ex.halted(r.db, r.binding) == "proceeds_review"
        assert ex.lookup(r.db, r.binding, r.plan) == (sale,) and r.calls.count("POST") == 2
    else:
        assert retained * PRICE == limit * D(".45")
        buys = r.stage("buy", 20)
        assert all(b.size == D("3436.49") for b in buys)
        assert set(r.positions) == STOCKS | {"BIL"} and r.positions["BIL"] == retained
        assert r.calls.count("POST") == 22
    replay(r.db, r.disposable_databases, binding=r.binding)


def test_return_from_55_preserves_stock_positions(account):
    r = account
    targets = ("0.55", "1")
    r.load(0, targets)
    r.stage("buy", 21)
    r.load(1, targets)
    assert r.plan.stock_return == "proportional-v1"
    sale, = r.stage("sell", 1)
    assert sale.symbol == "BIL" and sale.size == D("562.489")
    original = r.positions.copy()
    assert set(original) == STOCKS and r.cash == D("56268.82")
    buys = r.stage("buy", 20)
    assert [b.size for b in buys] == [D("2812.44")] * 12 + [D("2812.43")] * 8
    assert r.positions == {b.symbol: original[b.symbol] + b.size / PRICE for b in buys}
    assert r.cash == D("20.10") and r.calls.count("POST") == 42
    r._checkpoint()


@pytest.mark.parametrize("fault", ["permission", "cash"])
def test_return_stays_held_without_proof(returning, fault):
    r = returning
    if fault == "permission":
        r.permit = lambda: None
        assert r.claim() is None and set(r.positions) == {"BIL"}
        assert r.calls.count("POST") == 41
    else:
        sales = r.stage("sell", 1)
        r.cash -= D(".01")
        assert r.claim() is None and ex.lookup(r.db, r.binding, r.plan) == sales
        assert r.calls.count("POST") == 42
    assert ex.halted(r.db, r.binding) == "proceeds_review"


def test_lost_stock_acknowledgment_is_lookup_only(returning, disposable_database):
    r = returning
    sale, = r.stage("sell", 1)
    first, sibling, *rest = r.claim()
    assert first.size == D("6248.74")
    r.command = first

    def lose(raw):
        reply = r.exchange(raw)
        if r.calls[-1] == "POST":
            raise TimeoutError
        return reply

    r.peer = wire.SimulatedOrders(r.binding.account, lose, daily=True)
    r.now = r.pacer.reserve(max(r.now, r.earliest - READ), READ_COST + 3, READ) + READ
    before = len(r.calls)
    assert r.step(r.cutoff) == "unknown" and ex.halted(r.db, r.binding) == "lost_receipt"

    def changed_sale(image):
        stage = image["history"]["history"][-1]
        assert stage["kind"] == "stage" and stage["requests"][0] == first.request
        stage["evidence"]["sales"][0]["fee"] = "2.58"

    replay(r.db, r.disposable_databases, changed_sale, binding=r.binding)
    r.now += timedelta(seconds=3)
    r.orders[broker.client_id(first)].update(status="filled", filled_qty="62.4874",
                                             filled_avg_price="100", filled_at=r.now.isoformat())
    with psycopg.connect(disposable_database, autocommit=True) as other:
        assert ex.lookup(other, r.binding, r.plan) == (sale, first, sibling, *rest)
        for expected in ("filled", "held"):
            assert dispatch.step(other, r.binding, r.plan, r.peer, r.evidence, lambda: r.now,
                                 eligible=r.permit) == expected
        assert ex.halted(other, r.binding) == "lost_receipt" and ex.status(other, r.binding, sibling) == "ready"
        assert r.calls[before:] == ["GET", "POST", "GET"] and r.calls.count("POST") == 43
        assert other.execute("UPDATE roth_execution.intents SET size=size+0.01 WHERE request=%s",
                             (first.request,)).rowcount == 1
        with pytest.raises(ValueError):
            ex.lookup(other, r.binding, r.plan)
