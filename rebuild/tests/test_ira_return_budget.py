"""Synthetic decision and cent-allocation checks. No credentials or live authority."""

from datetime import timedelta
from decimal import Decimal as D, localcontext
from random import Random

import pytest

from aegis_ira import broker, capital, daily_fees, execution, guard
from aegis_ira import guard_journal as journal
from aegis_ira.guard_exercise import sample


def change(row, **values):
    return row.model_copy(update=values)


def plan_for(case="posted"):
    base, e, now = sample(case)
    p = change(base, commitments=D(0), stock_return="proportional-v1")
    return p, e, now


def decision(p, e, now):
    return guard.evaluate(p, change(e, plan_hash=guard.fingerprint(p)), now)


def test_allocate_whole_cents_in_plan_order():
    equal = dict(AAA=D(5), BBB=D(5), CCC=D(5))
    assert guard._proportional(equal, D("14.98")) == dict(AAA=D(5), BBB=D("4.99"), CCC=D("4.99"))
    # Weight by principal, not by gross. Award the spare cent to the larger remainder.
    mixed = dict(AAA=D(3), BBB=D(7))
    assert guard._proportional(mixed, D("9.94")) == dict(AAA=D("2.99"), BBB=D("6.95"))
    assert guard._proportional(mixed, D("9.93")) == dict(AAA=D("2.98"), BBB=D("6.95"))
    assert guard._proportional(mixed, D("50")) == mixed


@pytest.mark.parametrize("original,room", [
    ([], "0"), (["1.99"], "10"), (["2", "2"], "3.99"),
    (["2", "200"], "100"), (["2.001"], "5"), (["3"], "2.001"),
])
def test_all_names_or_hold(original, room):
    with pytest.raises(ValueError):
        guard._proportional(dict(enumerate(map(D, original))), D(room))


def test_conservation_and_proportions_for_3000_baskets():
    rng = Random(573)
    for _ in range(3000):
        n = rng.randint(1, 20)
        original = {i: D(rng.randint(200, 9999999)).scaleb(-2) for i in range(n)}
        total = sum(original.values())
        posted = (total * D(rng.randint(9000, 10100)) / 10000).quantize(D(".01"))
        room = min(total, posted - D(n // 2).scaleb(-2))
        result = guard._proportional(original, room)
        assert list(result) == list(original) and sum(result.values()) == room
        for i, amount in result.items():
            ideal = (original[i] - 1) * (room - n) / (total - n)
            assert 2 <= amount <= original[i] and abs(amount - 1 - ideal) < D(".01")


@pytest.mark.parametrize("case", ["sale", "posted"])
def test_direction_and_original_seal(case):
    p, e, now = plan_for(case)
    a, b, bill = p.lines
    assert decision(p, e, now).stage == ("sell" if case == "sale" else "buy")
    for changed in (
        change(p, exposure=D(".55")), change(p, exposure=D(".7")),
        change(p, reuse_posted=False), change(p, commitments=None),
        change(p, defensive_bill="posted-v1"), change(p, lines=(a, b)),
        change(p, lines=(a, b, change(bill, buy=D(2)))),
        change(p, lines=(a, b, change(bill, sell=D(99)))),
        change(p, lines=(change(a, sell=D(1)), b, bill)),
    ):
        assert not guard.return_shape(changed)
        assert decision(changed, e, now).reason == "direction"
    over = change(p, lines=(change(a, buy=a.buy + D(".01")), b, bill))
    assert decision(over, e, now).reason == "capital"
    # The decision must fit including the penny reserve even after a favorable fill.
    tight = change(p, lines=(a, b, change(bill, raw_close=D(100))))
    assert decision(tight, e, now).reason == "funding"


def test_authority_and_serialization():
    p, _, _ = plan_for()
    old, _, _ = sample("sale")
    binding = execution.Binding(account=p.account, mandate="d"*64, first=p.opening - timedelta(days=1),
                                capital=p.capital, compound=True, reuse_posted=True,
                                order_protocol=daily_fees.PROTOCOL)
    assert "stock_return" not in old.model_dump() and "stock_return" not in binding.model_dump()
    p = change(p, capital=D("10000.30"))
    previous = change(old, exposure=D(0))
    assert capital.return_policy(binding, previous, p) is None
    active = change(binding, stock_return="proportional-v1")
    capital.verify(active, p)
    assert capital.return_policy(active, previous, p) == p.stock_return
    for prior in (None, old, change(old, exposure=D(".25"))):
        assert capital.return_policy(active, prior, p) is None
    for unauthorized in (binding, change(active, first=p.opening), change(active, order_protocol=None),
                         change(active, order_protocol="simulated-http-v1"), change(active, reuse_posted=False),
                         change(active, compound=False)):
        with pytest.raises(ValueError):
            capital.verify(unauthorized, p)
    with pytest.raises(ValueError):
        guard.Plan.model_validate(change(p, stock_return="other"))


def test_funding_source_reserve_and_posting():
    p, e, now = plan_for()
    sale, = e.sales
    posted = D("9999.99")
    short = change(sale, fee=sale.gross - posted)
    proof = change(e, cash=posted, power=posted, sales=(short,))
    assert decision(p, proof, now).stage == "buy"
    assert decision(change(p, stock_return=None), proof, now).stage == "hold"
    assert decision(p, change(proof, cash=posted - D(".01")), now).reason == "posting"
    assert decision(p, change(proof, pending_transfer=True), now).reason == "funds"
    assert decision(p, change(proof, commitments=None), now).reason == "funds"
    assert decision(p, change(proof, cash=D(4), power=D(4),
                              sales=(change(short, gross=D(5), fee=D(1)),)), now).reason == "funding"
    assert sum(guard.purchase_budgets(p, posted).values()) == D("9999.98")
    for cash, power, settled in [(6, 7, 6), (7, 6, 7), (7, 7, 6)]:
        adjusted = change(p, cash=D(cash), power=D(power), settled=D(settled), commitments=D(5))
        assert sum(guard.purchase_budgets(adjusted, D(9990)).values()) == D("9990.99")
    with localcontext() as ctx:
        ctx.prec = 4
        result = guard.purchase_budgets(p, D("9999.99"))
    assert sum(result.values()) == D("9999.98")
    for bad in (None, D("1.001"), D(0), D(-2), D("NaN")):
        with pytest.raises(ValueError):
            guard.purchase_budgets(p, bad)


def test_net_is_part_of_request_even_when_ceiling_binds():
    p, e, _ = plan_for()
    sale, = e.sales
    digest = guard.fingerprint(p)

    def orders(*receipts):
        return list(journal._intents(p, digest, "buy", sales=receipts))

    a, b = orders(sale), orders(change(sale, fee=sale.fee + D(".01")))
    assert len(a) == len(b) == 2
    for first, second in zip(a, b, strict=True):
        assert first.size == second.size and first.request != second.request
        assert broker.client_id(first) == broker.client_id(second)
    for sales in ((), (sale, sale), (change(sale, quantity=D(99)),)):
        with pytest.raises(ValueError):
            orders(*sales)


def test_retained_close_marks_and_exposure_floor():
    p, _, _ = plan_for()
    a, b, bill = p.lines
    partial = change(p, lines=(a, b, change(bill, raw_close=D(100), sell=D(55))), exposure=D(".55"))
    assert sum(guard.purchase_budgets(partial, D("5600")).values()) == D("5500.00")
    with pytest.raises(ValueError):
        guard.purchase_budgets(partial, D("5499.99"))
    retained = change(p, lines=(change(a, start=D(10)), b, bill))
    assert sum(guard.purchase_budgets(retained, D("10020")).values()) == D("8999.97")


def fixed_return(case="posted", *, quantity=D(55), price=D(100)):
    p, e, now = plan_for(case)
    a, b, bill = p.lines
    p = change(p, stock_return="fixed-sale-v1", exposure=D(".55"),
               lines=(change(a, buy=D("3000")), change(b, buy=D("2499.99")),
                      change(bill, raw_close=D(100), sell=quantity)))
    if case == "posted":
        sale = change(e.sales[0], quantity=quantity, gross=quantity * price, fee=D(".11"))
        net = sale.gross - sale.fee
        holding = change(e.inventory[-1], position=bill.start - quantity)
        e = change(e, inventory=(*e.inventory[:-1], holding), sales=(sale,), cash=net, power=net)
    return p, e, now


@pytest.mark.parametrize("price,budget,strict", [
    ("95", "5224.88", "hold"), ("100", "5499.88", "hold"), ("101", "5499.99", "buy"),
])
def test_fixed_sale_preserves_quantity_and_reduces_only_stock_budgets(price, budget, strict):
    p, e, now = fixed_return(price=D(price))
    digest = guard.fingerprint(p)
    sale, = journal._intents(p, digest, "sell")
    assert sale.symbol == "BIL" and sale.size == e.sales[0].quantity == 55
    assert decision(p, e, now).stage == "buy"
    prior = change(p, stock_return="proportional-v1")
    assert guard.fingerprint(prior) != digest and decision(prior, e, now).stage == strict
    orders = tuple(journal._intents(p, digest, "buy", sales=e.sales))
    assert [o.symbol for o in orders] == ["AAA", "BBB"]
    assert sum(o.size + 1 for o in orders) == D(budget)
    assert all(1 <= o.size <= line.buy - 1 for o, line in zip(orders, p.lines[:2], strict=True))


def test_fixed_sale_preserves_original_limits_before_and_after_posting():
    quantum = D(".000000001")
    for case in ("sale", "posted"):
        p, e, now = fixed_return(case, price=D(101))
        assert decision(p, e, now).stage == ("sell" if case == "sale" else "buy")
        a, b, bill = p.lines
        # The decision includes a penny of reserve, even with a profitable actual sale.
        tight = change(p, lines=(a, change(b, buy=D(2500)), bill))
        assert decision(tight, e, now).reason == "funding"
        for invalid in (change(p, lines=(change(a, start=quantum), b, bill)),
                        change(p, lines=(a, b, change(bill, sell=bill.start))),
                        change(p, lines=(a, b, change(bill, buy=D(2)))),
                        change(p, reuse_posted=False)):
            assert decision(invalid, e, now).reason == "direction"
        # Selling one quantum less leaves more than the original $4,500 sleeve.
        excess = change(p, lines=(a, b, change(bill, sell=bill.sell - quantum)))
        if e.sales:
            e = change(e, sales=(change(e.sales[0], quantity=bill.sell - quantum),),
                       inventory=(*e.inventory[:-1], change(e.inventory[-1], position=D(45) + quantum)))
        assert decision(excess, e, now).reason == "capital"
        with pytest.raises(ValueError, match="Retained BIL"):
            guard.purchase_budgets(excess, D(5554))


def test_fixed_sale_stock_limit_binds_even_when_cash_is_sufficient():
    p, e, now = fixed_return(quantity=D(60), price=D("93.34"))
    # $5,600.29 net plus $4,000 retained. Floor 55% of the revised NAV to cents.
    assert e.cash == D("5600.29") and decision(p, e, now).stage == "buy"
    assert sum(guard.purchase_budgets(p, e.cash).values()) == D("5280.15")
    assert decision(p, change(e, pending_transfer=True), now).reason == "funds"
    for field in ("cash", "power"):
        assert decision(p, change(e, **{field: e.cash - D(".01")}), now).reason == "posting"
    sale, = e.sales
    assert decision(p, change(e, sales=(change(sale, fee=D(".10")),)), now).reason == "posting"
    assert decision(p, change(e, sales=(change(sale, quantity=D(59)),)), now).reason == "sales"
    bad = change(e.inventory[-1], position=D("40.000000001"))
    assert decision(p, change(e, inventory=(*e.inventory[:-1], bad)), now).reason == "inventory"
    poor, proof, _ = fixed_return(price=D(".07"))
    assert decision(poor, proof, now).reason == "funding"


def test_fixed_sale_requires_the_bound_policy_and_prior_zero_for_a_partial_return():
    p, _, _ = fixed_return("sale")
    binding = execution.Binding(account=p.account, mandate="f"*64, first=p.close, capital=p.capital,
                                compound=True, reuse_posted=True, order_protocol=daily_fees.PROTOCOL,
                                stock_return="fixed-sale-v1")
    capital.verify(binding, p)
    previous = change(p, opening=p.close, close=p.close - timedelta(days=1), exposure=D(0),
                      lines=(change(p.lines[-1], sell=D(0)),), stock_return=None)
    assert capital.return_policy(binding, previous, p) == "fixed-sale-v1"
    for prior in (None, change(previous, exposure=D(".55")), change(previous, exposure=D(1))):
        assert capital.return_policy(binding, prior, p) is None
    with pytest.raises(ValueError):
        capital.verify(change(binding, stock_return="proportional-v1"), p)
    full, _, _ = plan_for()
    for net in (D("9500"), D("10200")):
        fixed = change(full, stock_return="fixed-sale-v1")
        assert guard.purchase_budgets(fixed, net) == guard.purchase_budgets(full, net)


def test_same_target_replacement_checks_retained_bill_before_selling():
    prior, e, now = fixed_return("sale")
    a, b, bill = prior.lines
    for shares, expected in [(D(55), "sell"), (D(52), "hold")]:
        # A subsequent stock replacement gets no exception for BIL drift.
        lines = (change(a, raw_close=D(100), start=shares, sell=shares, buy=D(0)),
                 change(b, buy=shares * 100 - 1), change(bill, start=D(45), sell=D(0)))
        plan = change(prior, stock_return=None, lines=lines, capital=shares * 100 + 4500)
        inventory = tuple(change(q, position=l.start) for q, l in zip(e.inventory, lines, strict=True))
        proof = change(e, inventory=inventory, approved_cap=plan.capital)
        checked = decision(plan, proof, now)
        assert checked.stage == expected
        if expected == "hold":
            assert checked.reason == "capital"
        assert decision(change(plan, stock_return="fixed-sale-v1"), proof, now).reason == "direction"
