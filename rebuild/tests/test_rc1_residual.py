"""Execution-only convergence at a current, supervised opening."""

from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from stocker_batch.planning import PlanningRefused
from stocker_batch.rc1_residual import remaining
from test_v3_allocation import book


def size(exposure="1", shares="16", cash="400", *, extra=None, prices=None, entry=False, **options):
    holding = book().holdings[0]
    plan = dict(shadow_book=book(holdings=[holding], entries=book().entries if entry else []).model_dump(mode="json"),
                target_core_exposure=exposure, shadow_nav="1000")
    account = SimpleNamespace(cash=D(cash), prior_equity=D("2000"))
    balances = ({"A": D(shares)} if shares else {}) | (extra or {})
    quotes = dict(A=D(100), N=D(80), BIL=D(100), X=D(40)) if prices is None else prices
    return remaining(plan, account, {"A": D(100)}, balances, quotes,
                     **(dict(resize=False, omitted=set(), unfinished={}) | options))


def test_missed_defense_uses_current_value_and_can_recover_after_selling():
    sells, buy = size("0", resize=True)
    assert sells["shares"] == "16" and buy["notional"] == "2000"
    assert size("0", None, "2000") == [buy]
    assert not size("0", None, "0", extra={"BIL": D(20)})
    sale, bill = size(".55")
    assert sale["retain"] == "8.8" and bill["notional"] == "900"
    assert size(".55", None, "2000", omitted={"A"}) == [bill]
    rest, = size("0", None, "1000", extra={"BIL": D(10)}, unfinished={"BIL": D(1000)})
    assert rest["security_id"] == "BIL" and rest["notional"] == "1000"


def test_old_name_counts_once_and_reversal_does_not_churn_retained_shares():
    old = {"X": D(10)}
    obsolete, sell, bill = size("0", extra=old, resize=True)
    assert obsolete["security_id"] == "X" and obsolete["shares"] == "10"
    assert sell["shares"] == "16" and bill["notional"] == "2400"
    assert size(extra=old, prices={}) == [obsolete]
    assert not size(shares="12.456", prices={"A": D(500)})
    assert size(entry=True) == [dict(security_id="N", notional="100")]


def test_continue_only_wanted_missed_or_confirmed_partial_buys():
    assert size(shares=None, cash="2000") == [dict(security_id="A", notional="100")]
    assert not size(shares=None, omitted={"A"})
    assert size(shares=".6", unfinished={"A": D("40"), "old": D(12)}) == [
        dict(security_id="A", notional="40")]
    assert not size(unfinished={"old": D(12)})


@pytest.mark.parametrize("bad", [
    dict(omitted={"A"}), dict(extra={"N": D(1)}, entry=True),
    dict(unfinished={"A": D("0.101")}), dict(extra={"X": D(-1)}),
    dict(exposure=".33"), dict(resize=True, prices={}),
    dict(exposure="0", extra={"X": D(1)}, prices={"A": D(1), "BIL": D(1)}),
])
def test_invalid_recovery_cannot_size(bad):
    with pytest.raises(PlanningRefused):
        size(**bad)
