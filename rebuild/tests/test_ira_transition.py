"""One-way Max sizing, membership continuity and cap falsifiers."""
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal as D, localcontext
from uuid import UUID

import pytest

from aegis_ira import transition as t
from test_ira_sizing import model


ACCOUNT = UUID(int=1017)
DAY = date.fromisoformat(model()["close"])


def inventory(prior=None, rows=(), cash=10000):
    return t.Inventory(account=ACCOUNT, cash=D(cash), power=D(cash), settled=D(cash), commitments=D(0),
                       previous_exposure=None if prior is None else D(prior), as_of=DAY, reconciled=True,
                       positions=tuple(t.Position(asset=UUID(int=i), symbol=sym, security=sid, quantity=D(q))
                                       for i, sid, sym, q in rows))


OWNED = [(1, "A", "AAA", 11), (2, "B", "BBB", 9), (3, "C", "CCC", 3)]
BILL = (5, "BIL", "BIL", 5)


def plan(inv, target=.375, cap="10000", full=False):
    return t._allocate(model(target, full=full), inv, account=ACCOUNT, cap=D(cap), reuse_posted=False)


def orders(p):
    return {row.symbol: (row.sell, row.buy) for row in p.lines}


def test_formation_parity_and_reserved_and_capped_funds():
    value = model()
    original = deepcopy(value)
    with localcontext() as ctx:
        ctx.prec = 3
        p = t.prepare(value, inventory(cash=30000), account=ACCOUNT, cap=D(10000))
    assert orders(p) == {"AAA": (0, 375), "BBB": (0, 750), "DDD": (0, D("187.5")), "BIL": (0, 6250)}
    assert p.cash == 30000 and not p.reuse_posted and value == original
    limited = inventory().model_copy(update=dict(commitments=D(2000)))
    assert plan(limited).lines == plan(inventory(cash=8000)).lines


def test_rotation_retains_drift_and_closes_only_exiting_asset():
    p = plan(inventory(".375", OWNED + [BILL], 9000))
    assert orders(p) == {"AAA": (0, 0), "BBB": (0, 0), "CCC": (3, 0),
                         "DDD": (0, D("185.81")), "BIL": (0, 0)}
    assert not p.reuse_posted
    assert all(not leg.sell and not leg.buy for leg in plan(inventory("1", OWNED[:2]), 1., full=True).lines)


def test_derisk_and_reenter_and_resize():
    p = plan(inventory("1", OWNED, 590), 0.)
    assert orders(p) == {"AAA": (11, 0), "BBB": (9, 0), "CCC": (3, 0), "BIL": (0, 1000)}
    p = plan(inventory("0", [BILL], 500), 1.)
    assert orders(p) == {"AAA": (0, 100), "BBB": (0, 200), "DDD": (0, 50), "BIL": (5, 0)}
    p = plan(inventory("1", OWNED, 590), .375)
    assert orders(p)["AAA"] == (D("7.25"), 0)


@pytest.mark.parametrize("inv", [
    inventory(None, [BILL]), inventory("1", OWNED[1:]), inventory("1", OWNED + OWNED[:1]),
    inventory("0", OWNED), inventory(".375", OWNED), inventory("1", OWNED + [BILL]),
    inventory("1", [(2, "A", "AAA", 3), *OWNED[1:]]),
    inventory("1", [(1, "A", "BAD", 3), *OWNED[1:]]),
    inventory("1", [(1, "X", "AAA", 3), *OWNED[1:]]),
    inventory().model_copy(update=dict(reconciled=False)), inventory().model_copy(update=dict(account=UUID(int=2))),
    inventory().model_copy(update=dict(settled=D(10001))), inventory().model_copy(update=dict(power=D(9998))),
    inventory().model_copy(update=dict(as_of=DAY - timedelta(days=1))),
    inventory().model_copy(update=dict(commitments=D(10001))), inventory(cash=2),
])
def test_requires_pinned_inventory_and_complete_basket(inv):
    with pytest.raises(ValueError):
        plan(inv)


def test_resize_requires_previous_journal_proof(monkeypatch):
    inv = inventory("1", OWNED)
    with pytest.raises(ValueError):
        t.prepare(model(), inv, account=ACCOUNT, cap=D(10000))
    first = plan(inventory())
    binding = t.execution.Binding(account=ACCOUNT, capital=D(10000), first=first.opening, mandate="3" * 64)
    monkeypatch.setattr(t.execution, "previous", lambda db, b: None)
    assert t.bound(None, binding, model(), inventory()) == first
    prior = first.model_copy(update=dict(opening=DAY))
    monkeypatch.setattr(t.execution, "previous", lambda db, b: prior)
    with pytest.raises(ValueError):
        t.bound(None, binding, model(), inv)
    inv = inventory(".375", OWNED + [BILL])
    assert t.bound(None, binding, model(), inv) == plan(inv)
    with pytest.raises(ValueError):
        t.bound(None, binding, model(), inv.model_copy(update=dict(as_of=DAY + timedelta(days=1))))


def test_no_implicit_cap_liquidation_or_stale_shared():
    with pytest.raises(ValueError):
        plan(inventory("1", OWNED), cap="200")
    with pytest.raises(ValueError):
        plan(inventory(), cap="100.001")
    with pytest.raises(ValueError):
        t.prepare(dict(model(), blocked=True), inventory(), account=ACCOUNT, cap=D(1000))


def test_all_lines_pin_exact_raw_close_by_asset_including_exits_and_bill():
    p = plan(inventory(".375", OWNED + [BILL], 9000))
    by_id = {UUID(v["asset_id"]): (v["symbol"], D(v["raw_close"])) for v in model()["marks"].values()}
    assert {line.asset: (line.symbol, line.raw_close) for line in p.lines} == by_id
    first = plan(inventory())
    assert all(line.raw_close == by_id[line.asset][1] for line in first.lines)
