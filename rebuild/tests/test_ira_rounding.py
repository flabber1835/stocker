"""The gross reserve is part of a disarmed plan, never a concession at dispatch."""

from copy import deepcopy
from decimal import Decimal as D, localcontext
from itertools import product

import pytest

from aegis_ira import guard, sizing, transition
from stocker_batch.rc1_fractional_sizing import Allocation
from test_ira_sizing import model
from test_ira_transition import ACCOUNT, inventory


def test_bounded_rounding_only_trims_the_last_leg():
    # All basket widths, from a shortfall through surplus, including $2 boundaries.
    tails = ("1.99", "2", "2.01", "2.09", "2.10", "6250")
    for count, extra, tail in product(range(1, 22), range(-12, 14), tails):
        symbols = {f"{i:02}": {"symbol": f"S{i:02}"} for i in range(count)}
        last = max(symbols)
        budgets = {sid: D(6250) for sid in symbols}
        budgets[last] = D(tail)
        initial = Allocation({}, budgets.copy(), {})
        cap = sum(budgets.values()) + D(extra) / 100
        result = sizing._reserve_rounding(initial, cap, symbols)
        assert initial.budgets == budgets
        missing = D(count // 2 - extra) / 100
        if extra < 0 or missing <= 0 or D(tail) - missing < 2:
            assert result is initial
        else:
            assert result.budgets == {**budgets, last: D(tail) - missing}
            assert 0 < missing <= D("0.10")
            assert all(x.status == "funded" for x in guard.funded_group(
                result.budgets, {}, cash=cap, power=cap, capacity=cap))


@pytest.mark.parametrize("target,expected", [
    (1., [("AAA", "200"), ("ZZZ", "99.99")]),
    (.5, [("AAA", "100"), ("ZZZ", "50"), ("BIL", "149.99")]),
])
def test_new_compound_plan_reserves_in_intent_order_before_seal(target, expected):
    data = model(target, full=True, swap=True)
    before = deepcopy(data)
    inv = inventory(cash=300)
    args = dict(account=ACCOUNT, cap=D(300), reuse_posted=False)
    fixed = transition._allocate(data, inv, **args)
    assert sum(line.buy for line in fixed.lines) == D(300)
    with localcontext() as ctx:
        ctx.prec = 3
        plan = transition._allocate(data, inv, **args, compound=True)
    assert [(line.symbol, line.buy) for line in plan.lines] == [(s, D(b)) for s, b in expected]
    assert sum(line.buy for line in plan.lines) == D("299.99")
    assert plan.cash == plan.settled == plan.power == plan.capital == D(300)
    assert data == before and fixed == transition.prepare(data, inv, **args)
    assert guard.fingerprint(plan) == guard.fingerprint(transition._allocate(data, inv, **args, compound=True))


@pytest.mark.parametrize("reuse,change,trim", [
    (True, {}, True), (False, {}, False), (True, {"settled": D("2.99")}, False),
    (True, {"power": D("2.99")}, False),
])
def test_estimated_exit_floors_subcents_and_never_hides_uncertain_funds(reuse, change, trim):
    # $298.009 marked exit plus $3 cash, less $1 committed. The plan
    # ceiling rounds up, but only $300 can be considered for the basket.
    inv = inventory("0", [(5, "BIL", "BIL", "2.98009")], cash=3)
    inv = inv.model_copy(update={"commitments": D(1), **change})
    plan = transition._allocate(model(1., full=True), inv, account=ACCOUNT, cap=D(300),
                                reuse_posted=reuse, compound=True)
    assert plan.capital == D("300.01") and plan.cash == 3
    assert [line.sell for line in plan.lines] == [0, 0, D("2.98009")]
    assert [line.buy for line in plan.lines] == [100, D("199.99") if trim else 200, 0]
