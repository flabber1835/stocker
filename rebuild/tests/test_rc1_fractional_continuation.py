"""A clipped or skipped fraction stays linked to its original holding episode."""

from copy import deepcopy
from decimal import Decimal as D, localcontext
from fractions import Fraction
from uuid import UUID

import psycopg
import pytest

from stocker_batch.rc1_fractional_continuation import continued, ownership, remaining
from stocker_batch.rc1_fractional_funding import allocate
from test_rc1_rehearsal_actions import Rehearsal


def fill(name="A", principal="10", cost="10"):
    return dict(security_id=name, status="reconciled", broker_status="filled",
                notional=principal, filled_shares="1", fill_price=cost)


def test_several_groups_consume_only_actual_fills_and_one_reserve_per_command():
    budgets = {"A": D(30), "B": D(12), "BIL": D(10), "C": D("1.99")}
    for cash, expected in [
            ("11", {"A": D(19), "B": D(12), "BIL": D(10), "C": D("1.99")}),
            ("1.99", {"A": D(19), "B": D(12), "BIL": D(10), "C": D("1.99")}),
            ("32", {"BIL": D(10), "C": D("1.99")}),
            ("20", {"C": D("1.99")}),
    ]:
        group = allocate(budgets, {}, account_cash=D(cash), buying_power=D(cash),
                         reserved_debit=D(0), pending_credit=D(0))
        receipts = {p.security_id: fill(p.security_id, str(p.notional), str(p.notional))
                    for p in group if p.notional}
        gross = {p.security_id: Fraction(p.notional) for p in group if p.notional}
        budgets = remaining(budgets, receipts, gross, skipped=budgets.keys() - receipts.keys())
        assert budgets == expected


@pytest.mark.parametrize("cost, expected", [
    ("9.99", {"A": D("2.01")}), ("9.991", {"A": D("2")}),
    ("9.996", {"A": D("2")}), ("10", {"A": D("2")}), ("10.001", {}),
])
def test_exact_cost_or_posted_debit_whichever_is_larger(cost, expected):
    with localcontext() as ctx:
        ctx.prec = 2
        assert remaining({"A": D(13)}, {"A": fill(cost=cost)}, {"A": Fraction(cost)}, skipped=set()) == expected


def test_only_positive_reviewed_partial_consumes_headroom():
    partial = fill(cost="3.0001") | dict(status="partial", broker_status="canceled")
    unsent = dict(security_id="B", notional="4", status="blocked", reason="PAPER_MARKET_WINDOW_ELAPSED")
    rejected = dict(security_id="C", notional="5", status="blocked", broker_status="rejected")
    assert remaining({"A": D(20), "B": D(5), "C": D(6)}, dict(A=partial, B=unsent, C=rejected),
                     {"A": Fraction("3.0001")}, skipped=set()) == {"A": D("15.99"), "B": D(5), "C": D(6)}


@pytest.mark.parametrize("budget, receipts, gross, skipped", [
    (D(30), {}, {}, set()), (D(30), {}, {"A": Fraction(10)}, {"A"}),
    (D(30), {"A": fill()}, {"A": Fraction(10)}, {"A"}),
    (D(30), {"A": fill()}, {}, set()), (D(30), {"A": fill()}, {"A": Fraction(9)}, set()),
    (D(30), {"A": fill()}, {"A": 10.0}, set()),
    (D(30), {"A": fill("B")}, {"A": Fraction(10)}, set()),
    (D(30), {"A": fill() | {"status": "unknown"}}, {"A": Fraction(10)}, set()),
    (D(30), {"A": fill() | {"broker_status": "canceled"}}, {"A": Fraction(10)}, set()),
    (D(30), {"A": fill() | {"approved_notional": "31"}}, {"A": Fraction(10)}, set()),
    (D(30), {"A": fill() | {"status": "blocked", "broker_status": "rejected"}}, {}, set()),
    (D(30), {"A": dict(security_id="A", notional="10", status="blocked")}, {}, set()),
    (D(10), {"A": fill()}, {"A": Fraction(10)}, set()),
    (D("2.001"), {}, {}, {"A"}), (D("-1"), {}, {}, {"A"}), (D("NaN"), {}, {}, {"A"}),
])
def test_incomplete_or_inconsistent_evidence_blocks_continuation(budget, receipts, gross, skipped):
    with pytest.raises(ValueError):
        remaining({"A": budget}, receipts, gross, skipped=skipped)


def test_real_formation_becomes_age_zero_then_age_one(disposable_database, tmp_path, monkeypatch):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        r = Rehearsal(db, disposable_database, tmp_path, monkeypatch)
        assets = {v: UUID(k) for k, v in r.plan["action_tickers"].items()} | {"BIL": UUID(int=999)}
        start = ownership(r.plan, assets)
        assert len(start) == 21 and len(r.plan["shadow_book"]["entries"]) == 20
        ticker = next(name for name in start if name != "BIL")
        assert start[ticker]["episodes"][0]["entry_session"] == r.plan["target_session"]
        for age in range(2):
            r.next()
            assert r.close() == "1"
            assert {lot["age"] for lot in r.plan["shadow_book"]["holdings"]} == {age}
            current = ownership(r.plan, assets)
            assert current == start
            assert continued({ticker: D(9)}, start, current, prior_exposure=D(1), exposure=D(1)) == {ticker: D(9)}


def owners():
    holdings = [dict(slot=slot, security_id="key", issuer_id="issuer", age=slot, shares="1", entry_signal="4")
                for slot in (1, 0)]
    book = dict(session="2026-12-14", cash="0", formation_started=True, initialized=True, holdings=holdings)
    plan = dict(shadow_book=book, action_tickers={"key": "A"}, close_session=book["session"],
                target_session="2026-12-15")
    assets = {"A": UUID(int=1), "BIL": UUID(int=2)}
    return plan, assets, ownership(plan, assets)


def test_only_a_fully_filled_command_releases_the_last_subminimum_budget():
    _, _, held = owners()
    partial = fill(principal="4", cost="3") | dict(status="partial", broker_status="canceled")
    left = remaining({"A": D(5)}, {"A": partial}, {"A": Fraction(3)}, skipped=set())
    assert left == {"A": D(1)}
    assert continued(left, held, held, prior_exposure=D(1), exposure=D(1)) == left
    assert remaining(left, {}, {}, skipped={"A"}) == left
    assert remaining({"A": D(5)}, {"A": fill(principal="3", cost="3")}, {"A": Fraction(3)}, skipped=set()) == {}


def test_complete_lot_set_and_bil_have_independent_lifetimes():
    plan, assets, old = owners()
    assert old["A"] == dict(security_id="key", asset_id=str(assets["A"]), episodes=[
        dict(slot=0, issuer_id="issuer", entry_session="2026-12-14"),
        dict(slot=1, issuer_id="issuer", entry_session="2026-12-11")])
    assert old["BIL"] == dict(security_id="BIL", asset_id=str(assets["BIL"]), episodes=[])
    balances = {"A": D(0), "BIL": D(4)}
    assert continued(balances, old, old, prior_exposure=D(".55"), exposure=D(".55")) == balances
    assert continued(balances, old, old, prior_exposure=D(".55"), exposure=D(1)) == {}
    plan["shadow_book"]["holdings"][0]["exit_reason"] = "stop"
    current = ownership(plan, assets)
    assert continued(balances, old, current, prior_exposure=D(".55"), exposure=D(".55")) == {"BIL": D(4)}
    plan["shadow_book"]["holdings"][1]["exit_reason"] = "review"
    assert continued(balances, old, ownership(plan, assets),
                     prior_exposure=D(".55"), exposure=D(".55")) == {"BIL": D(4)}
    assert continued({"BIL": D(4)}, old, old, prior_exposure=D(0), exposure=D(0)) == {"BIL": D(4)}


@pytest.mark.parametrize("change", [dict(entry_session="2026-12-09"), dict(issuer_id="other"), dict(slot=2)])
def test_same_ticker_cannot_resurrect_a_previous_episode(change):
    _, _, old = owners()
    new = deepcopy(old)
    new["A"]["episodes"][1].update(change)
    assert continued({"A": D(9)}, old, new, prior_exposure=D(1), exposure=D(1)) == {}


@pytest.mark.parametrize("fault", ["ticker", "uuid", "bill", "duplicate", "unknown", "slot", "budget"])
def test_conflicting_identity_or_remaining_amount_is_unproven(fault):
    _, _, old = owners()
    current = deepcopy(old)
    balances = {"A": D(9), "BIL": D(3)}
    if fault == "ticker":
        current["Z"] = current.pop("A")
    elif fault in {"uuid", "bill"}:
        current["A" if fault == "uuid" else "BIL"]["asset_id"] = str(UUID(int=9))
    elif fault == "duplicate":
        current["Z"] = current["A"]
    elif fault == "unknown":
        balances["Z"] = D(4)
    elif fault == "slot":
        current["A"]["episodes"][0]["slot"] = True
    else:
        balances["BIL"] = D("1.999")
    with pytest.raises(ValueError):
        continued(balances, old, current, prior_exposure=D(".55"), exposure=D(".55"))
