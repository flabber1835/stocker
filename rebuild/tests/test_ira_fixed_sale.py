"""One sealed BIL sale, paired account reads and independent cold recovery."""
from decimal import Decimal as D, ROUND_HALF_EVEN

import psycopg
import pytest

from aegis_ira import daily_fees, execution as ex, guard
import test_ira_daily_fees as daily
from test_ira_execution import replay
from test_ira_paired_dispatch import Paired, READ_COST
import test_ira_roundtrip as rotation


TARGETS = ("0", "0.55", "0.55", "1")
RETAINED = D("562.499955")


class Fixed(Paired):
    def post(self, cmd, quantity, lag):
        if cmd.side != "sell" or cmd.symbol != "BIL" or quantity != self.positions["BIL"]:
            return super().post(cmd, quantity, lag)
        # A full exit of the fractional remainder also posts to the nearest cent.
        gross = (quantity * daily.PRICE).quantize(D(".01"), rounding=ROUND_HALF_EVEN)
        self.sales.append(guard.Sale(asset=cmd.asset, broker=self.order_id(cmd.asset), quantity=quantity,
                                     gross=gross, fee=self.increment, filled=self.now))
        del self.positions["BIL"]
        self.cash += gross - self.increment
        self.power = self.cash
        self.now += rotation.POSTING


@pytest.fixture
def fixed(disposable_database, disposable_databases, monkeypatch):
    monkeypatch.setattr(rotation.mandate, "NAMES", rotation.NAMES)
    monkeypatch.setattr(rotation, "READ_COST", READ_COST)
    monkeypatch.setattr(daily, "READ_COST", READ_COST)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        yield Fixed(db, disposable_databases, order_protocol=daily_fees.PROTOCOL,
                    stock_return="fixed-sale-v1", paired_daily="net-accrual-v1")


def _sell(r, monkeypatch, price):
    r.load(0, TARGETS)
    r.stage("buy", 1)
    assert r.positions == {"BIL": D("1249.99")} and r.cash == D(".99")
    r.load(1, TARGETS)
    assert r.plan.stock_return == "fixed-sale-v1" and r.plan.capital == D("124999.99")
    assert [line.buy for line in r.plan.lines if line.buy] == [D("3437.49")] * 20
    original = guard.fingerprint(r.plan)
    with monkeypatch.context() as patch:
        patch.setattr(daily, "PRICE", D(price))
        sale, = r.stage("sell", 1)
    assert sale.symbol == "BIL" and sale.size == D("687.490045")
    assert r.positions == {"BIL": RETAINED} and r.settled == D(".99")
    assert RETAINED * 100 == D(".45") * r.plan.capital
    return sale, original


def _change_mode(image):
    stages = [e for e in image["history"]["history"] if e["kind"] == "stage"]
    assert len(stages) == 3
    for stage in stages[1:]:
        assert stage["plan"]["stock_return"] == "fixed-sale-v1"
        stage["plan"]["stock_return"] = "proportional-v1"


@pytest.mark.parametrize("price,gross,sec,posted,principals,residual", [
    (95, "65311.55", "1.35", "65311.18", ["3264.56"] * 8 + ["3264.55"] * 12, "20.10"),
    (100, "68749.00", "1.42", "68748.56", ["3436.43"] * 6 + ["3436.42"] * 14, "20.10"),
    (105, "72186.45", "1.49", "72185.94", ["3436.49"] * 20, "3456.14"),
])
def test_fixed_sale_resizes_only_stocks(fixed, monkeypatch, price, gross, sec, posted, principals, residual):
    r = fixed
    sale, sealed = _sell(r, monkeypatch, price)
    assert r.sales[0].gross == D(gross) and r.sales[0].fee == D(sec) + D(".01")
    assert r.cash == r.power == D(posted)
    revised = min(r.plan.capital, r.cash + RETAINED * 100)
    buys = r.stage("buy", 20)
    assert [b.symbol for b in buys] == sorted(rotation.STOCKS)
    assert [b.size for b in buys] == list(map(D, principals))
    group = sum(b.size + 1 for b in buys)
    assert group <= revised * D(".55") and group + RETAINED * 100 <= revised
    assert r.positions == {"BIL": RETAINED, **{b.symbol: b.size / 100 for b in buys}}
    assert r.cash == r.power == D(residual) and r.charges == {"CAT": D(".01"), "SEC": D(sec)}
    assert guard.fingerprint(r.plan) == sealed and ex.lookup(r.db, r.binding, r.plan) == (sale, *buys)
    assert len(r.orders) == r.calls.count("POST") == 22 and ex.halted(r.db, r.binding) is None
    replay(r.db, r.disposable_databases, _change_mode, binding=r.binding)


def test_fixed_sale_keeps_drift_until_a_full_exit(fixed, monkeypatch):
    r = fixed
    _sell(r, monkeypatch, 95)
    buys = r.stage("buy", 20)
    stocks = {b.symbol: b.size / 100 for b in buys}
    r.load(2, TARGETS)
    assert r.plan.stock_return is None and r.plan.capital == D("121561.18")
    assert (RETAINED * 100 / r.plan.capital).quantize(D(".0001")) == D(".4627")
    assert {d.subtype: d.net for d in r.statement.debits} == {"CAT": D("-.01"), "SEC": D("-1.35")}
    assert all(line.sell == line.buy == 0 for line in r.plan.lines)
    r.now = r.earliest  # Even a no-order paired confirmation must follow the opening quiet minute.
    r.stage("idle", 0)
    assert r.positions == {"BIL": RETAINED, **stocks} and r.cash == D("20.10")
    assert r.calls.count("POST") == 22 and ex.previous(r.db, r.binding) == r.plan

    r.load(3, TARGETS)
    assert not r.statement.debits and r.plan.stock_return == "fixed-sale-v1"
    sale, = r.stage("sell", 1)
    assert sale.symbol == "BIL" and sale.size == RETAINED and r.positions == stocks
    assert r.sales[0].gross == D("56250.00") and r.sales[0].fee == D("1.17")
    assert r.cash == r.power == D("56268.93")
    additions = r.stage("buy", 20)
    assert sum(b.size for b in additions) == D("56248.83")
    assert r.positions == {b.symbol: stocks[b.symbol] + b.size / 100 for b in additions}
    assert r.cash == r.power == D("20.10") and len(r.orders) == r.calls.count("POST") == 43
    assert ex.halted(r.db, r.binding) is None
    r._checkpoint()


@pytest.mark.parametrize("fault,reason", [("transfer", "transfer_review"), ("permission", "proceeds_review")])
def test_fixed_sale_requires_fresh_purchase_authority(fixed, monkeypatch, fault, reason):
    r = fixed
    sale, _ = _sell(r, monkeypatch, 95)
    if fault == "transfer":
        read = r.evidence
        r.evidence = lambda: read().model_copy(update={"pending_transfer": True})
    else:
        r.permit = lambda: None
    assert r.claim() is None and ex.halted(r.db, r.binding) == reason
    assert ex.lookup(r.db, r.binding, r.plan) == (sale,) and r.positions == {"BIL": RETAINED}
    assert r.calls.count("POST") == 2
