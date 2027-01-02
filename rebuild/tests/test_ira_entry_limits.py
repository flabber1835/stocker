"""Independent cent and admission boundaries for a single synthetic vacant slot."""
from datetime import timedelta
from decimal import Decimal as D, localcontext

import pytest

from aegis_ira import capital, daily_fees, execution, guard, guard_journal, transition
from aegis_ira.guard_exercise import sample


FULL, CAP = "settled-full-v1", "settled-cap-v1"


def changed(row, **fields):
    return row.model_copy(update=fields)


def plan(mode=CAP, *, cash="20", stock="520", bill="460", ceiling="27.50", gross="20"):
    base, _, _ = sample("sale")
    old, new, sleeve = base.lines
    proof = guard.EntryProof(mode=mode, slot=19, receipt="b" * 64, ceiling=D(ceiling))
    lines = (changed(old, start=D(1), raw_close=D(stock), buy=D(0)),
             changed(new, buy=D(gross)),
             changed(sleeve, start=D(1), raw_close=D(bill), sell=D(0)))
    return changed(base, exposure=D(".55"), cash=D(cash), power=D(cash), settled=D(cash),
                   capital=capital.ceiling(D(stock) + D(bill), D(cash), D(0)),
                   lines=lines, commitments=D(0), entry=proof)


def reading(p):
    _, evidence, now = sample("sale")
    positions = tuple(guard.Holding(asset=line.asset, symbol=line.symbol, position=line.start,
                                    observed=now, eligible_fractional_us_equity=True) for line in p.lines)
    return changed(evidence, plan_hash=guard.fingerprint(p), approved_cap=p.capital, inventory=positions,
                   cash=p.cash, settled=p.settled, power=p.power, commitments=p.commitments), now


def test_one_cent_cannot_be_created_by_rounded_nav_or_a_larger_mandate():
    # Exact NAV 1000.001 gives stock room 19.99955. Using the stored cent
    # ceiling 1000.01 instead would incorrectly authorize another cent.
    p = plan(stock="530.001", bill="440", cash="30", ceiling="19.99", gross="19.99")
    assert p.capital == D("1000.01")
    with localcontext() as ctx:
        ctx.prec = 4
        assert guard.entry_budget(p) == D("19.99")
    assert guard.evaluate(p, *reading(p)).stage == "buy"
    assert guard.entry_budget(changed(p, capital=D(2000))) == D("19.99")
    # Independently bind the whole-account test with a smaller mandate.
    # Stocks have over $29 of room and cash is $20.
    limited = changed(plan(bill="460.001", gross="19.89"), capital=D("999.90"))
    assert guard.entry_budget(limited) == D("19.89")


@pytest.mark.parametrize("mode", [FULL, CAP])
def test_only_the_unchanged_sleeve_may_drift(mode):
    p = plan(mode, stock="510", cash="30", gross="27.50")
    assert guard.entry_budget(p) == D("27.50")
    assert guard.evaluate(p, *reading(p)).stage == "buy"
    ordinary = changed(p, entry=None)
    assert "entry" not in ordinary.model_dump()
    assert guard.evaluate(ordinary, *reading(ordinary)).reason == "capital"
    old, new, bill = p.lines
    for gross in ("27.49", "27.51"):
        # Even with fresh, matching authority, arbitrary reductions are invalid.
        altered = changed(p, lines=(old, changed(new, buy=D(gross)), bill))
        assert guard.evaluate(altered, *reading(altered)).stage == "hold"


def test_cap_and_full_comparisons_preserve_principal_minimum():
    for cash in ("20", "2"):
        capped = plan(cash=cash, bill=str(480 - D(cash)), gross=cash)
        assert guard.entry_budget(capped) == D(cash)
        assert guard.evaluate(capped, *reading(capped)).stage == "buy"
        order, = guard_journal._intents(capped, guard.fingerprint(capped), "buy")
        assert order.symbol == "BBB" and order.size == D(cash) - 1
        strict = changed(capped, entry=changed(capped.entry, mode=FULL))
        with pytest.raises(ValueError):
            guard.entry_budget(strict)
        assert guard.evaluate(strict, *reading(strict)).stage == "hold"
    for invalid in (plan(cash="1.99", bill="478.01"), plan(ceiling="1.99"),
                    plan(stock="548.001", bill="431.999")):
        with pytest.raises(ValueError):
            guard.entry_budget(invalid)


def test_bad_entry_shapes_and_unsettled_balances():
    p = plan()
    old, new, bill = p.lines
    for bad in (
        changed(p, settled=D("19.99")), changed(p, power=D("19.99")), changed(p, power=D("20.01")),
        changed(p, commitments=D(".01")), changed(p, commitments=None), changed(p, exposure=D(".56")),
        changed(p, defensive_bill="posted-v1"), changed(p, stock_return="fixed-sale-v1"),
        changed(p, lines=(old, new)), changed(p, lines=(old, new, changed(bill, start=D(0)))),
        changed(p, lines=(old, new, changed(bill, sell=D(".01")))),
        changed(p, lines=(old, new, changed(bill, buy=D(2)))),
        changed(p, lines=(changed(old, sell=D(".01")), new, bill)),
        changed(p, lines=(old, changed(new, start=D(".000000001")), bill)),
        changed(p, lines=(changed(old, start=D(0), buy=D(2)), new, bill)),
    ):
        with pytest.raises(ValueError):
            guard.entry_budget(bad)
        assert guard.evaluate(bad, *reading(bad)).stage == "hold"


def test_original_ceiling_cannot_be_forged_even_when_cash_hides_the_difference():
    for bad in (plan(stock="450", bill="460", cash="90", gross="90", ceiling="90"),
                plan(ceiling="27.49"), plan(ceiling="27.51")):
        with pytest.raises(ValueError, match="original admission ceiling"):
            guard.entry_budget(bad)
        assert guard.evaluate(bad, *reading(bad)).stage == "hold"


def test_fresh_approval_binds_slot_receipt_and_original_ceiling():
    p = plan()
    e, now = reading(p)
    for fields in (dict(slot=0), dict(receipt="c" * 64)):
        revised = changed(p, entry=changed(p.entry, **fields))
        assert guard.entry_budget(revised) == guard.entry_budget(p)
        assert guard.evaluate(revised, e, now).stage == "hold"
    for fields in (dict(slot=True), dict(slot=-1), dict(slot=20), dict(receipt="xyz"),
                   dict(mode="other"), dict(ceiling=D("25.001"))):
        with pytest.raises(ValueError):
            guard.Plan.model_validate(changed(p, entry=changed(p.entry, **fields)))
    old, new, bill = e.inventory
    sale, = sample("posted")[1].sales
    for stale in (
        changed(e, approved_cap=p.capital + 1), changed(e, pending_transfer=True),
        changed(e, restored_lineage="e" * 64), changed(e, settled=None),
        changed(e, settled=D("19.99")), changed(e, cash=D("20.01")), changed(e, power=D("19.99")),
        changed(e, power=D("20.01")),
        changed(e, sales=(changed(sale, filled=now),)),
        changed(e, inventory=(old, new, changed(bill, position=D("1.000000001")))),
        changed(e, inventory=(old, changed(new, eligible_fractional_us_equity=False), bill)),
    ):
        assert guard.evaluate(p, stale, now).stage == "hold"
    assert guard.evaluate(p, e, now + timedelta(seconds=2, microseconds=1)).stage == "hold"


def test_only_a_verified_single_admission_can_create_a_proof():
    p = plan()
    candidate = changed(p, entry=None, lines=tuple(changed(q, buy=p.entry.ceiling) if q.buy else q
                                                  for q in p.lines))
    purchase, = (q for q in p.lines if q.buy)
    lot = dict(exit_reason=None)
    item = dict(intended="50", security_id="new", slot=19)
    book = dict(entries=[item], holdings=[lot], cash="50")
    mark = dict(asset_id=str(purchase.asset), symbol=purchase.symbol)
    model = dict(nav="1000", portfolio=dict(book=book), receipt="b"*64, marks=dict(new=mark))
    assert transition._settled_entry(candidate, model, CAP) == p
    for mutation in (dict(entries=[]), dict(entries=[item, item]), dict(cash="0"),
                     dict(holdings=[dict(exit_reason="sold")]), dict(entries=[dict(item, intended="49.99")])):
        with pytest.raises(ValueError):
            transition._settled_entry(candidate, dict(model, portfolio=dict(book=dict(book, **mutation))), CAP)
    for mutation in (dict(receipt="0"*64), dict(marks=dict(new=dict(mark, symbol="CCC")))):
        with pytest.raises(ValueError):
            transition._settled_entry(candidate, dict(model, **mutation), CAP)


def test_entry_policy_requires_the_paired_compound_binding():
    p = plan()
    b = execution.Binding(account=p.account, mandate="d" * 64, first=p.close, capital=p.capital,
                          compound=True, reuse_posted=True, order_protocol=daily_fees.PROTOCOL,
                          paired_daily="net-accrual-v1", stock_return="fixed-sale-v1", settled_entry=CAP)
    capital.verify(b, p)
    for fields in (dict(compound=False), dict(first=p.opening), dict(order_protocol=None),
                   dict(paired_daily=None), dict(stock_return=None), dict(stock_return="proportional-v1"),
                   dict(settled_entry=None), dict(settled_entry=FULL)):
        with pytest.raises(ValueError):
            capital.verify(changed(b, **fields), p)
