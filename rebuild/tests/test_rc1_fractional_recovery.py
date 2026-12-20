"""Recover only proven gross purchase budgets after gaps and reviewed exceptions."""

from datetime import timedelta
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from stocker_batch import execution, paper_morning, paper_open, rc1_account_basis, rc1_posted, rc1_supervised
from stocker_batch import rc1_fractional_continuation, rc1_targets, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import PlanningRefused
from test_rc1_approval import OPEN, journal
from test_rc1_catchup import CLOSE, PRIOR, context
from test_rc1_funding import approve
from test_rc1_posted_open import CashBroker
from test_rc1_reviewed_resolution import review
from test_rc1_targets import A, account


@pytest.mark.parametrize("case", ["partial", "completed", "skipped"])
def test_verified_skips_and_reviewed_partial_use_original_gross_budgets(monkeypatch, journal, case):
    cash = "1.99" if case == "skipped" else "100"
    a = account(account=CashBroker.account_id, session=str(OPEN), cash=cash, balances={"A": "1", "BIL": "1"})
    legs = [dict(symbol=s, asset_id=str(a.assets[s]), starting_shares="1", notional=q)
            for s, q in (("A", "30"), ("BIL", "50"))]
    owners = {
        "A": dict(security_id=str(A), asset_id=str(A), episodes=[dict(slot=0, issuer_id="one", entry_session=str(OPEN))]),
        "BIL": dict(security_id="BIL", asset_id=str(a.assets["BIL"]), episodes=[]),
    }
    proposal = dict(account=a.model_dump(mode="json"), session=str(OPEN), exposure="0.55",
                    request_id="a" * 64, plan_digest="b" * 64, legs=legs, funding=rc1_posted.POLICY,
                    ownership=owners, entry_slots={})
    client, digest = approve(monkeypatch, journal, a, proposal, CashBroker(OPEN, a.assets, price=5, interrupt=1))
    if case == "completed":
        client.interrupt = None
        execute = paper_open.execute_planned_buy

        def stop_after_first(db, broker, day, intent, *args, **kwargs):
            if intent["security_id"] == "BIL":
                raise SystemExit
            return execute(db, broker, day, intent, *args, **kwargs)

        monkeypatch.setattr(paper_open, "execute_planned_buy", stop_after_first)
        with pytest.raises(SystemExit):
            rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
        _, resolve = review(monkeypatch, journal, client, digest)
        assert resolve(unattempted=["BIL"])["status"] == "resolved"
    elif case == "partial":
        with pytest.raises(SystemExit):
            rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
        oid, = client.accepted
        raw = client.accepted[oid]
        raw.update(status="canceled", filled_qty="1", filled_at=None, filled_avg_price="5")
        client.cash, client.held["A"] = D(95), D(2)
        assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "partial"
        rows, resolve = review(monkeypatch, journal, client, digest)
        rows.append(dict(id="last", activity_type="FILL", order_id=raw["id"], symbol="A", side="buy",
                         transaction_time=client.timestamp, qty="1", price="5"))
        assert resolve(terminal_id=oid, unattempted=["BIL"])["status"] == "resolved"
    else:
        result = rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
        assert result["status"] == "verified" and not result["filled"] and not client.accepted
        later = paper_morning.utcnow() + timedelta(days=1)
        monkeypatch.setattr(paper_morning, "utcnow", lambda: later)
        monkeypatch.setattr(v3_broker, "activity_history", lambda *args: ([], ()))
    current = SimpleNamespace(account=a.account, session=OPEN + timedelta(days=1), recover_from=OPEN,
                              balances=client.held, cash=client.cash, cash_review=None, assets=a.assets)
    basis, _, _ = rc1_account_basis._verified(journal, current)
    remaining = {"partial": {"A": "24"}, "completed": {}, "skipped": {"A": "30"}}
    assert basis["fractional_history"]["remaining"] == remaining[case] | {"BIL": "50"}
    assert basis.get("fractional_completed", []) == (["A"] if case == "completed" else [])
    assert basis["interrupted"] == (case != "skipped")
    rc1_account_basis.confirm(journal, current, dict(basis=basis), client)
    with journal.transaction(force_rollback=True):
        journal.execute(f"DELETE FROM {execution.PREFLIGHT}")
        with pytest.raises(PaperReadBlocked):
            rc1_account_basis._verified(journal, current)


def recover(monkeypatch, targets, remaining, *, resize=False, balances=None, entry=False, omitted=None,
            ages=(0, 1, 2), completed=()):
    db, basis, plans, _ = context(monkeypatch, targets)
    a = account(recover_from=str(PRIOR), balances=balances if balances is not None else {"A": "1", "BIL": "1"})
    for i, plan in enumerate(plans):
        plan["shadow_book"]["session"] = plan["close_session"]
        plan["shadow_book"]["holdings"][0]["age"] = ages[i]
        plan["target_session"] = str((PRIOR, CLOSE, a.session)[i])
        if i < 2 or not entry:
            plan["shadow_book"]["entries"] = []
            plan["action_tickers"] = {str(A): "A"}
    if not entry:
        a = a.model_copy(update=dict(assets={k: a.assets[k] for k in ("A", "BIL")},
                                     quotes={k: a.quotes[k] for k in ("A", "BIL")}))
    owners = rc1_fractional_continuation.ownership(plans[0], a.assets)
    history = dict(approval_id="previous", exposure=targets[0], ownership=owners, remaining=remaining)
    basis.update(fractional=True, fractional_history=history, interrupted=resize, resizing=resize, omitted=omitted or {})
    if completed:
        basis["fractional_completed"] = list(completed)
    return rc1_targets._propose(db, CLOSE, a, require_panel=True)[0]


def test_continuing_budgets_cap_repair_and_retain_a_zero_missing_position(monkeypatch):
    targets = ("0.55",) * 3
    for resize in (True, False):
        p = recover(monkeypatch, targets, {"A": "12.34", "BIL": "3.21"}, resize=resize)
        assert p["funding"] == rc1_posted.POLICY and p["recovery_resize"] == resize
        assert [(leg["symbol"], leg["notional"]) for leg in p["legs"]] == [("A", "12.34"), ("BIL", "3.21")]
    p = recover(monkeypatch, targets, {"A": "0", "BIL": "1.50"}, balances={})
    assert p["fractional_residuals"] == {"A": "0"} and not p["recovery_resize"]
    assert [(leg["symbol"], leg["notional"]) for leg in p["legs"]] == [("BIL", "1.5")]
    p = recover(monkeypatch, targets, {"BIL": "0"}, balances={"A": "1"})
    assert not p["legs"] and p["fractional_residuals"] == {"BIL": "0"} and "funding" not in p


def test_budget_expires_at_intervening_resize_and_issuer_omissions_remain_separate(monkeypatch):
    p = recover(monkeypatch, ("0.55", "0", "0.55"), {"A": "20", "BIL": "10"})
    assert not p["legs"] and not p["recovery_resize"] and "funding" not in p
    p = recover(monkeypatch, ("0.55", "0", "0"), {"A": "20", "BIL": "10"})
    assert p["recovery_resize"] and p["legs"][0]["shares"] == "1"
    assert p["legs"][1]["symbol"] == "BIL" and p["legs"][1]["notional"] == "500"
    p = recover(monkeypatch, ("0.55",) * 3, {"BIL": "10"}, balances={}, omitted={"A": str(A)})
    assert p["issuer_admission"]["omitted"] == {"A": str(A)} and "fractional_residuals" not in p
    with pytest.raises(PlanningRefused):
        recover(monkeypatch, ("0.55",) * 3, {"A": "12"}, balances={}, omitted={"A": str(A)})


@pytest.mark.parametrize("exposure,cap", [("1", "100"), ("0.55", "55")])
def test_missed_appreciated_position_uses_one_slot_only_without_a_budget(exposure, cap):
    from stocker_batch import rc1_residual
    from test_v3_allocation import book

    lot = book().holdings[0].model_copy(update={"shares": D(2)})
    plan = dict(shadow_book=book(holdings=[lot], cash="800", entries=[]).model_dump(mode="json"),
                shadow_nav="1000", target_core_exposure=exposure)
    actual = SimpleNamespace(cash=D(2000), prior_equity=D(2000))

    def budget(*, resize=False, carry=None):
        result = rc1_residual.fractional(plan, actual, {"A": D(100)}, {}, {"A": D(100), "BIL": D(50)},
                                         resize=resize, omitted=set(), carry=carry or {}, spent=set())
        return result.budgets["A"]

    assert budget() == D(cap)
    assert budget(resize=True) == D(400) * D(exposure)
    for remainder in (D(0), D("12.34"), D("120")):
        assert budget(carry={"A": remainder}) == remainder
    actual.prior_equity = D("0.09")
    assert budget() == 0


def test_zero_exposure_retires_issuer_omission_even_if_target_returns(monkeypatch):
    admissions = []
    monkeypatch.setattr(rc1_targets.rc1_admission, "admit",
                        lambda p, _, missing, continuing: admissions.append((missing, continuing)))
    proposal = recover(monkeypatch, ("0.55", "0", "0.55"), {"BIL": "10"}, balances={}, omitted={"A": str(A)})
    assert admissions == [({}, {"A"})]
    assert any(leg["symbol"] == "A" and D(leg["notional"]) > 0 for leg in proposal["legs"])


def test_matching_endpoints_cannot_hide_a_broken_episode(monkeypatch):
    with pytest.raises(PlanningRefused) as failure:
        recover(monkeypatch, ("0.55",) * 3, {"A": "25"}, ages=(0, 3, 2))
    assert failure.value.reason == "RC1_RECOVERY_UNPROVEN"


def test_interrupted_resize_cannot_buy_a_fully_spent_holding_twice(monkeypatch):
    p = recover(monkeypatch, ("0.55",) * 3, {"BIL": "50"}, resize=True, completed=["A"])
    assert [(leg["symbol"], leg["notional"]) for leg in p["legs"]] == [("BIL", "50")]
    assert "fractional_residuals" not in p and p["recovery_completed"] == ["A"]
    p = recover(monkeypatch, ("0.55", "0.55", "1"), {"BIL": "50"}, resize=True, completed=["A"])
    assert p["legs"][-1]["symbol"] == "A" and p["legs"][-1]["notional"] == "380"
    assert "recovery_completed" not in p


def test_reversed_missed_defense_only_sizes_the_missing_bill(monkeypatch):
    p = recover(monkeypatch, ("0.55", "0", "0.55"), {"BIL": "50"}, balances={"A": "1"})
    assert [(leg["symbol"], leg["notional"]) for leg in p["legs"]] == [("BIL", "225")]
    assert not p["recovery_resize"]


def test_a_reduction_during_repair_cannot_release_a_previous_cap(monkeypatch):
    p = recover(monkeypatch, ("0.55",) * 3, {"A": "12", "BIL": "50"}, resize=True,
                balances={"A": "10", "BIL": "1"})
    assert p["legs"][0]["retain"] == "6.6" and p["legs"][1]["notional"] == "50"
    assert p.get("recovery_completed") == ["A"] and "fractional_residuals" not in p


def test_missing_new_entry_requires_fresh_issuer_checks_and_slot_priority(monkeypatch):
    seen = []
    monkeypatch.setattr(rc1_targets.rc1_admission, "admit", lambda p, *_: seen.append(p["legs"]))
    p = recover(monkeypatch, ("1",) * 3, {"A": "20"}, balances={}, entry=True)
    assert p["entry_slots"] == {"N": 1}
    assert [(leg["symbol"], leg["notional"]) for leg in p["legs"]] == [("N", "20"), ("A", "20")]
    assert seen == [p["legs"]]
