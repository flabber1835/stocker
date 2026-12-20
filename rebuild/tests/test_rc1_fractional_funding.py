"""Current PAPER purchase vectors from 1b965da16d7e, independent of order submission."""

from decimal import Decimal as D, localcontext
from hashlib import sha256
from itertools import product

import pytest

from stocker_batch.rc1_fractional_funding import Purchase, allocate


def group(budgets, slots, cash, *, power=None, credit="0", debit="0"):
    return allocate(budgets, slots, account_cash=D(cash), buying_power=D(power or cash),
                    pending_credit=D(credit), reserved_debit=D(debit))


def test_surplus_waits_for_another_authorized_purchase():
    cash = D(1050)
    first, = group({"A": D(1000)}, {"A": 1}, cash)
    assert first == Purchase("A", D(1000), D(999), D(0), "funded")
    cash -= first.notional
    assert cash == D(51)
    assert group({}, {}, cash) == ()
    later, = group({"B": D(51)}, {"B": 2}, cash)
    assert later == Purchase("B", D(51), D(50), D(0), "funded")


def test_pending_posting_and_continuation_from_fractional_flow():
    budgets = {"C": D(1000), "B": D(5000), "A": D(5000)}
    slots = {"B": 1, "A": 0}
    first = group(budgets, slots, "700", credit="309", debit=".01")
    assert first == (
        Purchase("A", D(5000), D("698.99"), D("4300.01"), "clipped"),
        Purchase("B", D(5000), None, D(5000), "insufficient_cash"),
        Purchase("C", D(1000), None, D(1000), "insufficient_cash"),
    )
    after = {p.security_id: p.obligation_if_filled for p in first}
    waiting = group(after, slots, "1.01", credit="309", debit=".01")
    assert all(p.status == "pending_credit" and p.notional is None for p in waiting)
    assert {p.security_id: p.obligation_if_filled for p in waiting} == after
    resumed = group(after, slots, "11000")
    assert [p.notional for p in resumed] == [D("4299.01"), D(4999), D(999)]
    assert resumed[0].notional + first[0].notional + 2 == budgets["A"]
    assert [p.notional for p in group(budgets, slots, "11000")] == [D(4999), D(4999), D(999)]


def test_entries_precede_other_increases_and_residuals_do_not_consume_cash():
    budgets = {"B": D(4), "A": D(4), "Y": D("2.00"), "Z": D("1.99")}
    with localcontext() as ctx:
        ctx.prec = 2
        result = group(budgets, {"Y": 19, "Z": 0}, "5.999", power="5.998")
    assert result == (
        Purchase("Z", D("1.99"), None, D(0), "cash_residual"),
        Purchase("Y", D(2), D(1), D(0), "funded"),
        Purchase("A", D(4), D("2.99"), D(0), "clipped"),
        Purchase("B", D(4), None, D(4), "insufficient_cash"),
    )


@pytest.mark.parametrize("cash,power,debit,credit,amount,status", [
    ("3", "2", "0", "0", "1", "funded"),
    ("1.999", "2", "0", "0", None, "insufficient_cash"),
    ("2.001", "2", ".002", ".001", None, "pending_credit"),
    ("0", "0", ".01", "2", None, "insufficient_cash"),
])
def test_cash_limit_before_rounding(cash, power, debit, credit, amount, status):
    row, = group({"A": D(2)}, {}, cash, power=power, debit=debit, credit=credit)
    assert (row.notional, row.status) == (D(amount) if amount else None, status)


@pytest.mark.parametrize("budget,slots,override", [
    (D("2.001"), {}, {}), (2.0, {}, {}), (D(-1), {}, {}), (D("NaN"), {}, {}),
    (D(3), {}, {"power": "3.001"}), (D(3), {}, {"credit": "-1"}),
    (D(3), {}, {"debit": "Infinity"}), (D(3), {"A": 20}, {}),
    (D(3), {"A": True}, {}), (D(3), {"A": 1, "B": 1}, {}),
])
def test_refuse_invalid_inputs(budget, slots, override):
    with pytest.raises(ValueError):
        group({"A": budget}, slots, "2", **override)


def paper_cases():
    """Vary the leading budget, posted cash, buying power, debit and pending credit."""
    for budget, cash, margin, debit, credit in product(
            ("0", "1.99", "2", "2.01", "3.99", "4", "9", "5000"),
            ("0", "1.99", "1.999", "2", "2.01", "3.99", "4", "5.99", "700", "11000"),
            ("-1", "0", "1"), ("0", ".001", ".01"), ("0", ".01", "309")):
        budgets = {"B": D(1000), "A": D(5000), "Y": D(2), "Z": D(budget)}
        funds = dict(account_cash=D(cash), buying_power=max(D(0), D(cash) + D(margin)),
                     pending_credit=D(credit), reserved_debit=D(debit))
        yield budgets, {"Y": 19, "Z": 0}, funds


def test_against_pinned_paper_purchase_groups():
    # Generated from 1b965da16d7e's order_of_operations, PostingFunds,
    # purchase_notional and funded_notional over the same 2,160 groups.
    fingerprint = sha256()
    for budgets, slots, funds in paper_cases():
        for row in allocate(budgets, slots, **funds):
            record = (f"{row.security_id} {row.notional or 0:.2f} "
                      f"{row.obligation_if_filled:.2f} {row.status}\n")
            fingerprint.update(record.encode())
    assert fingerprint.hexdigest() == "814a90fe61a657d551dad96dcf677c435be0fc21ec3373e57cac84a3303f098a"
