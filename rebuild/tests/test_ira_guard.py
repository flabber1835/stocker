"""Adversarial simulated openings. No provider, persistent mandate or broker identifiers."""

from datetime import date, timedelta
from decimal import Clamped, Decimal as D, InvalidOperation, Rounded, Subnormal, localcontext
from uuid import UUID

import pytest

from aegis_ira import guard as g
from aegis_ira import guard_exercise as demo


def change(row, **values):
    return row.model_copy(update=values)


def pinned(plan, e, **values):
    revised = change(plan, **values)
    return revised, change(e, plan_hash=g.fingerprint(revised))


def check(plan, evidence, now, expected):
    result = g.evaluate(plan, evidence, now)
    assert result.trading is False and result.held is True
    assert (result.stage if result.stage != "hold" else result.reason) == expected


def test_installed_diagnostic_has_no_execution_output(monkeypatch):
    assert demo.exercise() == {"synthetic_cases": 21, "held": True, "trading": False}
    with pytest.raises(ValueError):
        demo.sample("live")
    monkeypatch.setattr(demo, "evaluate", lambda *args: g.Decision(stage="buy", reason="broken"))
    with pytest.raises(ValueError):
        demo.exercise()


@pytest.mark.parametrize("cause,change_set", [
    ("mandate", dict(account=UUID(int=2))), ("mandate", dict(approved_cap=D(9999))),
    ("mandate", dict(plan_hash="b"*64)), ("host", dict(lineage="b"*64)),
    ("host", dict(held=False)), ("host", dict(trading=True)), ("host", dict(incident=True)),
    ("host", dict(independent_close=False)), ("host", dict(restored_lineage="c"*64)),
    ("restriction", dict(roth_active_unrestricted_usd=False)), ("restriction", dict(fractional=False)),
    ("restriction", dict(multiplier=2)), ("restriction", dict(max_multiplier=4)),
    ("reconcile", dict(exclusive=False)), ("reconcile", dict(reconciled=False)),
    ("reconcile", dict(open_orders=1)), ("funds", dict(commitments=None)),
    ("funds", dict(pending_transfer=True)), ("funds", dict(settled=None)),
    ("window", dict(market_open=False)), ("invalid", dict(power=0.0)), ("invalid", dict(open_orders=False)),
    ("invalid", dict(commitments=D("-1"))), ("invalid", dict(cash=D("NaN"))),
    ("invalid", dict(settled=D("0.001"))), ("invalid", dict(fractional=1)),
])
def test_independent_vetoes(cause, change_set):
    plan, e, now = demo.sample("formation")
    check(plan, change(e, **change_set), now, cause)


def test_account_identity_and_frozen_plan():
    p, e, now = demo.sample("formation")
    for edited in [change(p, capital=D("10001")), change(p, account=UUID(int=1234)),
                   change(p, reuse_posted=False), change(p, exposure=D(".5"))]:
        check(edited, e, now, "mandate")
    check(change(p, lines=(change(p.lines[0], buy=D("1.999")),)), e, now, "invalid")
    check(change(p, exposure=D(2)), e, now, "invalid")
    p, e = pinned(p, e, account=UUID(int=0))
    check(p, change(e, account=p.account), now, "mandate")


def test_equivalent_permutation_trailing_zero_and_signed_zero_have_one_fingerprint():
    plan, e, now = demo.sample("formation")
    x, y = plan.lines
    edited = change(plan, lines=(y, change(x, start=D("-0.0000000000"), buy=D("5500.0000"))),
                    exposure=D("0.5500"), capital=D("1e4"))
    assert g.fingerprint(plan) == g.fingerprint(edited)
    check(edited, e, now, "buy")
    for amount in [D("5500.00001"), D("5500.000000000000000000000000000000001")]:
        check(change(edited, lines=(y, change(x, buy=amount))), e, now, "invalid")


def _compare_fixed(value, places):
    """Compare with the original quantization, including the sign and scale of zero."""
    try:
        if type(value) is not D or not value.is_finite() or value and value.adjusted() >= 16:
            raise ValueError("Invalid decimal")
        with localcontext() as ctx:
            ctx.prec = 64
            expected = (value or D(0)).quantize(D(1).scaleb(-places))
        if expected != value:
            raise ValueError("Inexact decimal")
    except (ArithmeticError, TypeError, ValueError) as error:
        with pytest.raises(type(error)) as actual:
            g.fixed(value, places)
        assert actual.value.args == error.args
    else:
        assert g.fixed(value, places).as_tuple() == expected.as_tuple()


@pytest.mark.parametrize("places", [2, 9])
def test_fixed_skips_rescaling_only_for_canonical_amounts(monkeypatch, places):
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.traps[Rounded] = True
        monkeypatch.setattr(g, "localcontext", lambda: pytest.fail("Already at the required scale"))
        for digits in ("0", "-0", "1", "-120", "9" * (16 + places), "1" + "0" * (16 + places)):
            _compare_fixed(D(f"{digits}E-{places}"), places)


@pytest.mark.parametrize("places", [2, 9])
def test_fixed_preserves_exponent_limits_and_traps(places):
    largest = D("9" * 16 + "." + "9" * places)
    unit = D(f"1E-{places}")
    with localcontext() as ctx:
        ctx.Emin, ctx.Emax = -places, 15
        _compare_fixed(largest, places)
        _compare_fixed(unit, places)
        ctx.Emax = 14
        for trapped in (False, True):
            ctx.traps[InvalidOperation] = trapped
            _compare_fixed(largest, places)
        ctx.Emin = 1 - places
        ctx.traps[Subnormal] = True
        _compare_fixed(unit, places)
        ctx.Emin = -places
        ctx.clamp = 1
        for trapped in (False, True):
            ctx.traps[Clamped] = trapped
            _compare_fixed(unit, places)


@pytest.mark.parametrize("value,places", [
    (D("-0E+100"), 2), (D("1.200"), 2), (D("1.201"), 2), (D("1E-10"), 9),
    (D("1E-19"), 19), (D("1E+2"), -2), (D("1.00"), 2.0), (D("1.00"), D(2)),
    (D("NaN"), 2), (D("Infinity"), 9), (1, 2),
])
def test_fixed_other_scales_and_invalid_inputs(value, places):
    _compare_fixed(value, places)


def test_settled_only_rotation_must_be_fully_viable_before_sale():
    p, e, now = demo.sample("sale")
    p, e = pinned(p, e, reuse_posted=False)
    check(p, e, now, "funding")
    for cash, expected in [(D("10000"), "funding"), (D("10000.01"), "sell")]:
        revised, current = pinned(p, e, cash=cash, power=cash, settled=cash)
        check(revised, change(current, cash=cash, power=cash, settled=cash), now, expected)


def test_sale_feasibility_counts_commitments_and_rounding_but_never_spends_marks(monkeypatch):
    p, e, now = demo.sample("sale")
    monkeypatch.setattr(g.funding, "allocate", lambda *a, **kw: pytest.fail("Cannot fund from marks"))
    check(p, e, now, "sell")
    check(p, change(e, commitments=D(".30")), now, "funding")
    p, e = pinned(p, e, cash=D("100"), power=D("100"), settled=D(0))
    lower = change(p.lines[-1], raw_close=D("99.99"))
    p, e = pinned(p, e, lines=(*p.lines[:-1], lower))
    check(p, change(e, cash=p.cash, power=p.power), now, "funding")


@pytest.mark.parametrize("sleeve", [False, True])
def test_retained_inventory_must_follow_last_fill_on_both_sleeves(sleeve):
    p, e, now = demo.sample("posted")
    x, y, z = p.lines
    a, b, c = e.inventory
    if sleeve:
        x, a = change(x, symbol="BIL"), change(a, symbol="BIL")
        z, c = change(z, symbol="CCC"), change(c, symbol="CCC")
    x = change(x, start=D(1), raw_close=D(100), buy=D("5400"))
    a = change(a, position=D(1))
    p, e = pinned(p, e, lines=(x, y, z), exposure=D(".45") if sleeve else D(1))
    check(p, change(e, inventory=(a, b, c)), now, "buy")
    check(p, change(e, inventory=(change(a, observed=now-timedelta(seconds=2)), b, c)), now, "sales")
    revised, current = pinned(p, e, lines=(change(x, raw_close=D("100.01")), y, z))
    check(revised, change(current, inventory=(a, b, c)), now, "capital")


def test_market_window():
    p, e, now = demo.sample("formation")
    for difference, expected in [(-181, "window"), (-180, "buy"), (599, "buy"), (600, "window")]:
        stamp = now + timedelta(seconds=difference)
        shifted = change(e, observed=stamp, inventory=tuple(change(q, observed=stamp) for q in e.inventory))
        check(p, shifted, stamp, expected)
    check(p, e, now + timedelta(seconds=2), "buy")
    check(p, e, now + timedelta(seconds=2, microseconds=1), "stale")
    check(p, e, now.replace(tzinfo=None), "window")
    check(p, change(e, observed=now+timedelta(seconds=1)), now, "stale")
    check(p, change(e, observed=now-timedelta(seconds=1)), now, "stale")
    for day in (date(2026, 12, 25), date(2026, 12, 29)):
        check(*pinned(p, e, close=day), now, "session")
    check(*pinned(p, e, opening=date(2027, 1, 1)), now, "session")
    # July opening is 13:30 UTC. The exchange calendar decides daylight saving.
    june = now.replace(month=7, day=7, hour=13)
    plan, fresh = pinned(p, e, close=date(2026, 7, 6), opening=june.date())
    check(plan, change(fresh, observed=june, inventory=tuple(change(q, observed=june) for q in e.inventory)), june, "buy")


def test_asset_and_direction():
    p, e, now = demo.sample("sale")
    a, b, bill = p.lines
    x, y, z = e.inventory
    for values in (dict(symbol="ZZZ"), dict(asset=x.asset), dict(eligible_fractional_us_equity=False)):
        check(p, change(e, inventory=(x, y, change(z, **values))), now, "asset")
    check(p, change(e, inventory=(x, y)), now, "asset")
    check(p, change(e, inventory=(x, y, z, z)), now, "asset")
    check(change(p, lines=(*p.lines[:-1], change(p.lines[-1], raw_close=D(0)))), e, now, "invalid")
    check(p, change(e, inventory=(x, y, change(z, position=D(99)))), now, "inventory")
    check(p, change(e, inventory=(x, y, change(z, position=D(-1)))), now, "invalid")
    for lines in ((a, a, bill), (a, change(b, symbol=a.symbol), bill)):
        check(*pinned(p, e, lines=lines), now, "asset")
    for line in (change(bill, sell=D("100.000000001")), change(bill, buy=D(3))):
        check(*pinned(p, e, lines=(a, b, line)), now, "direction")
    check(*pinned(p, e, lines=(change(a, buy=D("5500.01")), b, bill)), now, "capital")
    check(*pinned(p, e, lines=(change(a, buy=D("1.99")), b, bill)), now, "minimum")


def test_sale_group_must_match_before_buy():
    p, e, now = demo.sample("posted")
    s, = e.sales
    for modified in (dict(broker=UUID(int=0)), dict(asset=p.lines[0].asset), dict(fee=s.gross),
                     dict(quantity=D(99)), dict(filled=now+timedelta(seconds=1)),
                     dict(filled=now-timedelta(minutes=4)), dict(filled=now.replace(tzinfo=None))):
        check(p, change(e, sales=(change(s, **modified),)), now, "sales")
    check(p, change(e, sales=(s, s)), now, "sales")
    x, y, z = e.inventory
    check(p, change(e, inventory=(x, y, change(z, observed=now-timedelta(seconds=2)))), now, "sales")
    check(p, change(e, inventory=(x, y, change(z, position=D("0.000000001")))), now, "inventory")
    check(p, change(e, sales=()), now, "inventory")
    check(p, change(e, sales=(change(s, fee=D("0.21")),)), now, "posting")
    check(p, change(e, settled=D("10000.10")), now, "posting")
    check(p, change(e, cash=e.cash*2, power=e.power*2), now, "posting")
    check(p, change(e, power=D(0)), now, "posting")
    check(*pinned(p, e, reuse_posted=False), now, "funding")
    check(p, e, now, "buy")


def test_two_sales_and_repeated_broker_identity():
    p, e, now = demo.sample("posted")
    s, = e.sales
    extra = change(p.lines[-1], symbol="CCC", asset=UUID(int=104), start=D("0.25"), sell=D("0.25"))
    p, e = pinned(p, e, lines=p.lines+(extra,))
    e = change(e, inventory=e.inventory+(change(e.inventory[-1], symbol="CCC", asset=extra.asset),))
    check(p, e, now, "sales")
    credit = change(s, asset=extra.asset, quantity=extra.sell, gross=D("0.51"), fee=D("0.01"))
    e = change(e, cash=e.cash+D("0.50"), sales=(s, credit))
    check(p, e, now, "sales")
    e = change(e, sales=(s, change(credit, broker=UUID(int=9802))))
    # A discrepancy below the ordinary dollar tolerance is still stale buying power.
    check(p, e, now, "posting")
    check(p, change(e, power=e.cash), now, "buy")
    delayed = change(e.inventory[0], observed=now-timedelta(seconds=1))
    last = change(s, filled=now)
    for sales in ((e.sales[1], last), (last, e.sales[1])):
        check(p, change(e, power=e.cash, sales=sales, inventory=(delayed, *e.inventory[1:])), now, "sales")


def test_account_ceiling_includes_retained_holdings_and_sleeve():
    p, e, now = demo.sample("formation")
    a, b = p.lines
    x, y = e.inventory
    for original, retained, index in ((a, x, 0), (b, y, 1)):
        lines, inventory = list(p.lines), list(e.inventory)
        lines[index] = change(original, start=D(1), raw_close=D(100))
        inventory[index] = change(retained, position=D(1))
        revised, current = pinned(p, change(e, inventory=tuple(inventory)), lines=tuple(lines))
        check(revised, current, now, "capital")
        lines[index] = change(lines[index], buy=original.buy-D(100))
        check(*pinned(p, current, lines=tuple(lines)), now, "buy")
    for exposure in ("0.5499999999999999999", "0.5500000000000000001"):
        check(*pinned(p, e, exposure=D(exposure)), now, "capital")
    check(p, change(e, commitments=D("0.11")), now, "capital")
    check(p, change(e, commitments=D("0.10")), now, "funding")
    check(p, change(e, commitments=D("0.09")), now, "buy")
    with localcontext() as ctx:
        ctx.prec = 3
        check(p, e, now, "buy")


def test_full_twenty_plus_bill_and_overflow():
    p, e, now = demo.sample("formation")
    for count, expected in [(20, "buy"), (21, "slots")]:
        lines = [change(p.lines[0], asset=UUID(int=200+i), symbol=f"T{i}", buy=D(250)) for i in range(count)]
        inventory = [change(e.inventory[0], asset=t.asset, symbol=t.symbol) for t in lines]
        # The sleeve has no equity slot, even when first in the source plan.
        revised, current = pinned(p, e, lines=(p.lines[1], *lines))
        check(revised, change(current, inventory=(e.inventory[1], *inventory)), now, expected)


def test_exit_only_and_idle():
    for case, stage in (("sale", "sell"), ("posted", "idle")):
        p, e, now = demo.sample(case)
        reduced, current = pinned(p, e, lines=(p.lines[-1],))
        check(reduced, change(current, inventory=(e.inventory[-1],)), now, stage)
    p, e, now = demo.sample("formation")
    check(*pinned(p, e, lines=tuple(change(line, buy=D(0)) for line in p.lines)), now, "idle")


@pytest.mark.parametrize("mode", ["missing", "duplicate", "wrong principal", "residual"])
def test_never_accept_partial_or_modified_funding(monkeypatch, mode):
    from dataclasses import replace

    p, e, now = demo.sample("formation")
    original = g.funding.allocate

    def clipped(*args, **kwargs):
        a, b = original(*args, **kwargs)
        if mode == "missing":
            return a,
        if mode == "duplicate":
            return a, a
        if mode == "residual":
            return a, replace(b, obligation_if_filled=D("0.01"))
        return replace(a, notional=a.notional-D("0.01")), b

    monkeypatch.setattr(g.funding, "allocate", clipped)
    check(p, e, now, "funding")


def test_plan_pins_prices_and_inventory_has_no_price_input():
    p, e, now = demo.sample("formation")
    a, b = p.lines
    check(change(p, lines=(change(a, raw_close=D("109.98")), b)), e, now, "mandate")
    check(change(p, lines=(change(a, raw_close=D("100.0030")), b)), e, now, "buy")
    prior = e.inventory[0].model_dump()
    with pytest.raises(ValueError):
        g.Holding(**prior, price=D("110"))
    check(p, change(e, inventory=(change(e.inventory[0], observed=now - timedelta(seconds=3)),
                                  e.inventory[1])), now, "stale")


def test_adverse_bil_gap_requires_posted_net_and_blocks_entire_underfunded_group():
    plan, e, now = demo.sample("posted")
    # Sell 100 BIL at 99.90 instead of the 100.003 closing reference.
    sales = (change(e.sales[0], gross=D("9990")),)
    lagging = change(e, sales=sales, cash=D("9989.80"))
    check(plan, lagging, now, "posting")
    check(plan, change(lagging, power=lagging.cash), now, "capital")
    # A favorable gap may fill the same basket. It cannot increase the order sizes.
    gain = change(e, sales=(change(e.sales[0], gross=D("10500")),), cash=D("10499.80"), power=D("10499.80"))
    check(plan, gain, now, "buy")
    assert [line.buy for line in plan.lines] == [5500, 4500, 0]
