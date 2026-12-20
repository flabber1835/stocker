"""Qualification at the prior close, before issuer admission and posting limits."""

from datetime import date
from decimal import Decimal as D, localcontext
from hashlib import sha256
from itertools import product

import pytest

from stocker_batch.rc1_fractional_sizing import Allocation, allocate
from stocker_batch.wealth_v3 import Book, Entry, Holding


def lot(slot, sid, quantity="1", exit_reason=None):
    return Holding(slot=slot, security_id=sid, issuer_id=sid, shares=D(quantity),
                   entry_signal=D(10), exit_reason=exit_reason)


def entry(slot, sid, intended):
    return Entry(slot=slot, security_id=sid, issuer_id=sid, intended=D(intended))


def book(holdings, *entries):
    return Book(session=date(2026, 12, 18), cash=D(0), formation_started=True, initialized=bool(holdings),
                holdings=holdings, entries=entries)


@pytest.mark.parametrize("target,retain,budgets", [
    ("0", "0", {"BIL": D("999.99")}),
    ("0.55", "1.1", {"Z": D("49.50"), "BIL": D(450)}),
    ("1", "2", {"Z": D(90)}),
])
def test_resize_values_departing_shares_but_keeps_only_continuing_lots(target, retain, budgets):
    shadow = book([lot(0, "A", "2"), lot(1, "A", "1", "stop"), lot(2, "E", "3", "review")],
                  entry(19, "Z", "90"))
    result = allocate(shadow, D(1000), D(target), cash=D(300), balances={"A": D(4), "E": D(3)},
                      quotes={"A": D(100), "E": D(100), "Z": D(11), "BIL": D(3)}, resize=True, carry={})
    assert result.retain == {"A": D(retain), "E": 0}
    assert list(result.budgets.items()) == list(budgets.items())


def test_share_floor_precedes_cent_floor_but_fresh_entries_deduct_unrounded_dollars():
    with localcontext() as ctx:
        ctx.prec = 2
        result = allocate(book([lot(0, "A")]), D(3), D(1), cash=D(1), balances={},
                          quotes={"A": D(3), "BIL": D(10)}, resize=True, carry={})
        assert result.budgets == {"A": D(".99")}
        formation = book([], entry(19, "A", 10), entry(0, "Z", "3.009"))
        result = allocate(formation, D(10), D(1), cash=D(10), balances={},
                          quotes={"A": D(4), "Z": D(3), "BIL": D(1)}, resize=True, carry={})
    assert list(result.budgets.items()) == [("Z", 3), ("A", D("6.99"))]
    assert result.entry_slots == {"Z": 0, "A": 19}


def test_same_exposure_preserves_stock_and_bill_shares_and_reserves_deferred_budgets_once():
    shadow = book([lot(0, "A"), lot(1, "X"), lot(2, "E", "3", "stop")], entry(3, "Z", 300))
    args = dict(cash=D(200), balances={"A": D(37), "E": D(3), "BIL": D(4)},
                quotes={"A": D(10), "X": D(10), "E": D(10), "Z": D(10), "BIL": D(100)}, resize=False)
    carry = {"X": D(60), "A": D(50), "BIL": D(7)}
    result = allocate(shadow, D(1000), D(".55"), carry=carry, **args)
    assert result.retain == {"E": 0}
    assert list(result.budgets.items()) == [("Z", 63), ("A", 50), ("BIL", 7), ("X", 60)]
    # An issuer omission is neither a filled position nor an outstanding purchase.
    omitted = allocate(shadow, D(1000), D(".55"), carry={}, omitted=frozenset({"X"}), **args)
    assert omitted == Allocation({"E": D(0)}, {"Z": D(165)}, {"Z": 3})
    dust = allocate(shadow, D(1000), D(".55"), carry={"X": D(0)}, **args)
    assert dust.budgets == {"Z": D(165), "X": D(0)}
    with pytest.raises(ValueError):
        allocate(shadow, D(1000), D(".55"), carry={}, **args)


def test_reviewed_migration_nets_held_entrants_and_exits_only_the_obsolete_balance():
    shadow = book([], entry(0, "X", 250), entry(1, "A", 250), entry(2, "Y", 250))
    balances = {"X": D(10), "A": D(30), "Y": D(25), "O": D(50)}
    args = dict(cash=D(200), balances=balances, resize=True, carry={},
                quotes={"X": D(10), "A": D(10), "Y": D(10), "O": D(3), "BIL": D(100)})
    with pytest.raises(ValueError):
        allocate(shadow, D(1000), D(1), **args)
    result = allocate(shadow, D(1000), D(1), reviewed_outside=frozenset(balances), **args)
    assert result == Allocation({"A": D(25), "O": D(0)}, {"X": D(150)}, {"X": 0})


def test_unfunded_entry_keeps_a_proven_zero_until_exit_without_a_sale():
    args = dict(shadow_nav=D(100), exposure=D(1), cash=D(100), balances={}, quotes={"A": D(7), "BIL": D(3)})
    first = allocate(book([], entry(0, "A", ".009")), **args, resize=True, carry={})
    assert first == Allocation({}, {}, {})
    quiet = allocate(book([lot(0, "A")]), **args, resize=False, carry={"A": D(0)})
    assert quiet == Allocation({}, {"A": D(0)}, {})
    departing = book([lot(0, "A", "1", "stop")])
    with pytest.raises(ValueError):
        allocate(departing, **args, resize=False, carry={"A": D(0)})
    assert allocate(departing, **args, resize=False, carry={}, omitted={"A"}) == Allocation({}, {}, {})


@pytest.mark.parametrize("override", [
    dict(quotes={"A": D(1)}), dict(quotes={"A": D(0), "BIL": D(1)}),
    dict(quotes={"A": D("NaN"), "BIL": D(1)}), dict(balances={"A": D("1.0000000001")}),
    dict(cash=-1), dict(exposure=D(".65")), dict(omitted={"A"}),
    dict(carry={"A": D(".001")}), dict(carry={"O": D(12)}), dict(carry={"BIL": D(3)}),
    dict(carry={"A": D(5)}, resize=True), dict(shadow_nav=D(".5")),
    dict(book=book([lot(0, "A"), lot(1, "A", "1", "review")])),
    dict(book=book([lot(0, "A", "1", "stop")]), carry={"A": D(10)}),
])
def test_unconfirmed_or_inconsistent_basis_is_rejected(override):
    terms = dict(book=book([lot(0, "A")]), shadow_nav=D(10), exposure=D(1), cash=D(2), balances={"A": D(3)},
                 quotes={"A": D(1), "BIL": D(1)}, resize=False, carry={})
    with pytest.raises(ValueError):
        allocate(**(terms | override))


def paper_cases():
    shadow = book([lot(0, "A", "1.001"), lot(1, "X", "2.015"), lot(2, "E", "3", "stop")],
                  entry(19, "Z", "95.555"))
    for resize, exposure, cash, price, amount in product(
            (False, True), ("0", ".55", "1"), ("0", "2.45", "1000", "5000"), ("3", "91.53"),
            ("0", ".000000001", "1.125", "12.5")):
        held, carry = {}, {}
        if resize or D(exposure):
            held = {"A": D("4.25"), "E": D("2.001")}
            if D(amount):
                held["X"] = D(amount)
            if not resize:
                carry["X"] = D("25.01")
        if resize or D(exposure) < 1:
            held["BIL"] = D("2.99")
        yield dict(book=shadow, shadow_nav=D("1000.03"), exposure=D(exposure), cash=D(cash),
                   balances=held, quotes={"A": D("17.2"), "X": D(price), "E": D(25), "Z": D(11), "BIL": D(price)},
                   resize=resize, carry=carry)


def test_pinned_paper_sizing():
    # Prior-close sale targets and gross budgets in execution order from 1b965da16d7e.
    fingerprint = sha256()
    for inputs in paper_cases():
        result = allocate(**inputs)
        for sid, qty in result.retain.items():
            fingerprint.update(f"retain {sid} {qty:.9f}\n".encode())
        for sid, budget in result.budgets.items():
            fingerprint.update(f"budget {sid} {budget:.2f}\n".encode())
        fingerprint.update(b"\n")
    assert fingerprint.hexdigest() == "5987899386d27e060641ddba3592a54797d8ae91ab7e99c1c27b328ef1a353cc"
