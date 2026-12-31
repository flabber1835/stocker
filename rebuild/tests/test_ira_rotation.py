"""Offline rotation vetoes before the first and each subsequent sale."""

from decimal import Decimal as D
from hashlib import sha256
from uuid import UUID

import psycopg
import pytest

from aegis_ira import dispatch, execution as ex, guard
from aegis_ira.guard_exercise import sample
from test_ira_execution import BINDING, NOW, Fixture


def permission(plan, binding, now):
    return dispatch.Permission(account=plan.account, mandate=binding.mandate, plan_hash=guard.fingerprint(plan),
                               observed=now, allowed=True)


def restored_stop(db, binding, disposable_databases):
    assert ex.halted(db, binding) == "proceeds_review"
    archive = ex.capture(db, binding)
    with psycopg.connect(disposable_databases(), autocommit=True) as restored:
        ex.initialize(restored, binding)
        assert ex.restore(restored, binding, archive, sha256(archive).hexdigest()) == {
            "restored": True, "held": True, "trading": False,
        }
        assert ex.halted(restored, binding) == "proceeds_review"
        assert ex.capture(restored, binding) == archive


@pytest.mark.parametrize("reuse", [True, False], ids=["expected-proceeds", "settled-only"])
def test_first_sale_needs_room_for_the_entire_group(disposable_database, disposable_databases, reuse):
    plan, before, start = sample("sale")
    binding = BINDING.model_copy(update=dict(reuse_posted=reuse))
    # Both cases cover the two gross budgets but miss the one-cent group reserve.
    cash = D(0) if reuse else D("10000")
    bill = plan.lines[-1].model_copy(update=dict(raw_close=D(100)))
    plan = plan.model_copy(update=dict(lines=(*plan.lines[:-1], bill), cash=cash, power=cash,
                                       settled=cash, reuse_posted=reuse))
    before = before.model_copy(update=dict(cash=cash, power=cash, settled=cash, plan_hash=guard.fingerprint(plan)))
    assert guard.evaluate(plan, before, start).reason == "funding"
    eligible = permission(plan, binding, start) if reuse else None
    with psycopg.connect(disposable_database, autocommit=True) as db:
        ex.initialize(db, binding)
        assert dispatch.begin(db, binding, plan, before, start, eligible=eligible) is None
        assert not db.execute("SELECT 1 FROM roth_execution.openings").fetchone()
        assert not db.execute("SELECT 1 FROM roth_execution.delivery").fetchone()
        restored_stop(db, binding, disposable_databases)


@pytest.mark.parametrize(("price", "unsettled", "exposure", "can_continue"), [
    pytest.param("49.9900", D(0), D(1), False, id="slippage"),
    pytest.param("49.9989", D(0), D(1), False, id="short-one-cent-after-fee"),
    # The first isolates funding with sufficient NAV. The second isolates exposure with sufficient cash.
    pytest.param("49.9989", D(1), D(1), False, id="unsettled-cash-cannot-bridge-gap"),
    pytest.param("49.9989", D(0), D(".9"), False, id="sale-loss-reduces-exposure-ceiling"),
    pytest.param("49.9990", D(0), D(1), True, id="exact-net-boundary"),
    pytest.param("50.0100", D(0), D(1), True, id="favorable-fill"),
])
def test_next_sale_replaces_earlier_estimate_with_posted_net(
        disposable_database, disposable_databases, price, unsettled, exposure, can_continue):
    plan, before, start = sample("sale")
    aaa, bbb, bill = plan.lines
    lines = (aaa.model_copy(update=dict(start=D(100), sell=D(100), buy=D(0), raw_close=D("50.003"))),
             bbb.model_copy(update=dict(buy=plan.capital * exposure)),
             bill.model_copy(update=dict(raw_close=D("50.003"))))
    plan = plan.model_copy(update=dict(lines=lines, cash=unsettled, power=unsettled, exposure=exposure))
    holdings = tuple(q.model_copy(update=dict(position=line.start)) for q, line in zip(before.inventory, lines))
    before = before.model_copy(update=dict(inventory=holdings, plan_hash=guard.fingerprint(plan),
                                           cash=unsettled, power=unsettled))
    assert guard.evaluate(plan, before, start).stage == "sell"

    def fill(order):
        if order["symbol"] == "AAA":
            order.update(filled_avg_price=price, filled_at=start.isoformat())
        else:
            order.update(id=str(UUID(int=9802)))

    peer = Fixture(failure=fill)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        ex.initialize(db, BINDING)
        first, second = dispatch.begin(db, BINDING, plan, before, start, eligible=permission(plan, BINDING, start))
        assert (first.symbol, second.symbol) == ("AAA", "BIL")
        assert dispatch.step(db, BINDING, plan, peer.adapter, lambda: before, lambda: start,
                             eligible=lambda: permission(plan, BINDING, start)) == "filled"
        sale = guard.Sale(asset=aaa.asset, broker=UUID(int=9801), quantity=D(100),
                          gross=D(price) * 100, fee=D("0.20"), filled=start)
        net = sale.gross - sale.fee
        assert (net + D("5000.30") >= D("10000")) is can_continue
        current = tuple(q.model_copy(update=dict(position=D(0) if q.asset == aaa.asset else q.position,
                                                  observed=NOW)) for q in holdings)
        balance = unsettled + net
        after = before.model_copy(update=dict(cash=balance, power=balance, observed=NOW, inventory=current, sales=(sale,)))
        peer.status = "accepted"
        result = dispatch.step(db, BINDING, plan, peer.adapter, lambda: after, lambda: NOW,
                               eligible=lambda: permission(plan, BINDING, NOW))
        if can_continue:
            assert result == "pending" and ex.halted(db, BINDING) is None
            assert peer.calls == ["GET", "POST", "GET", "POST"]
        else:
            assert result == "held" and ex.status(db, BINDING, second) == "ready"
            assert dispatch.step(db, BINDING, plan, peer.adapter, lambda: after, lambda: NOW,
                                 eligible=lambda: permission(plan, BINDING, NOW)) == "held"
            assert peer.calls.count("POST") == 1
            restored_stop(db, BINDING, disposable_databases)
