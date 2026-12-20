"""Exercise issuer admission and fractional continuation on synthetic closing panels."""

from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from stocker_batch import rc1_admission, rc1_fractional_continuation, rc1_posted, rc1_preview, rc1_targets
from stocker_batch.planning import PlanningRefused
from test_rc1_admission import reference
from test_rc1_fractional_targets import case
from test_rc1_issuer_reference import COMMON, asset


def decision(balances, cash, remaining, *, target="1", entry=True):
    inputs = case(target, balances=balances, cash=cash)
    plan, account = inputs["plan"], inputs["account"]
    plan["measurement_state"] = {"live": False}
    book = plan["shadow_book"]
    if not entry:
        book["entries"] = []
        del plan["action_tickers"]["new"], account.assets["A"], account.quotes["A"]
    # Both lots started at today's open. The sale decision was only made at the close.
    prior = dict(close_session="2026-12-17", target_session=plan["close_session"],
                 action_tickers={"held": "X", "sold": "Z"},
                 shadow_book=dict(session="2026-12-17", cash="1000", formation_started=True, initialized=False,
                                  entries=[dict(slot=h["slot"], security_id=h["security_id"],
                                                issuer_id=h["issuer_id"], intended="100") for h in book["holdings"]]))
    owners = rc1_fractional_continuation.ownership(prior, account.assets)
    history = dict(approval_id="previous", exposure="1", ownership=owners, remaining=remaining)
    return plan, account.model_copy(update={"fractional_history": history})


def propose(monkeypatch, plan, account, *, collision=False):
    db = Mock()
    db.execute.return_value.fetchone.return_value = ("a" * 64, "b" * 64, b"panel")
    day = account.price_session
    reference(monkeypatch, account.assets, datetime(2026, 12, 21, 14, 31, tzinfo=timezone.utc), collision=collision)
    monkeypatch.setattr(rc1_targets.v3_cycle, "approved", lambda *args: plan)

    def panel(*args, instruments, prices, **kwargs):
        prices.update(account.quotes)
        for name, uid in account.assets.items():
            if name != "BIL":
                instruments[name] = asset(name, number=uid.int), COMMON, day
        return {sid: str(account.assets[name]) for sid, name in plan["action_tickers"].items()}

    monkeypatch.setattr(rc1_targets, "_identities", panel)
    proposal, capture = rc1_targets._propose(db, day, account, require_panel=True)
    assert proposal["valuation"] == dict(source="prior-close-v1", session=str(day), capture=capture.hex())
    assert proposal["account"]["fractional_history"] == account.fractional_history
    rc1_preview._compile(proposal, bind_account=False)
    rc1_admission.validate(proposal)
    return proposal


@pytest.mark.parametrize("collision", [False, True])
def test_unfunded_retry_competes_with_fresh_entry_for_one_issuer(monkeypatch, collision):
    plan, account = decision({"Z": "1"}, "1900", {"X": "45"})
    proposal = propose(monkeypatch, plan, account, collision=collision)
    proof = proposal["issuer_admission"]
    assert proof["previous"] == {} and "fractional_residuals" not in proposal
    assert proposal["entry_slots"] == {"A": 7} and proposal["funding"] == rc1_posted.POLICY
    assert proposal["legs"][1]["notional"] == "200"
    retry = dict(symbol="X", asset_id=str(account.assets["X"]), starting_shares="0", notional="45")
    if collision:
        assert [leg["symbol"] for leg in proposal["legs"]] == ["Z", "A"]
        assert proof["withheld"] == [dict(leg=retry, conflict="A", issuer=proof["bindings"]["A"]["issuer"])]
        assert proof["omitted"] == {"X": retry["asset_id"]}
    else:
        assert proposal["legs"][2:] == [retry]
        assert proof["withheld"] == [] and proof["omitted"] == {}


def test_never_funded_exit_retires_the_budget_without_a_sale(monkeypatch):
    plan, account = decision({"X": "8"}, "1200", {"Z": "60"}, entry=False)
    assert not rc1_targets.needs_prices(plan, None)
    assert rc1_targets.needs_prices(plan, account.fractional_history)
    proposal = propose(monkeypatch, plan, account)
    assert proposal["legs"] == [] and proposal["entry_slots"] == {}
    assert proposal["ownership"].keys() == {"X", "BIL"}
    assert {"issuer_admission", "funding", "fractional_residuals"}.isdisjoint(proposal)
    account.fractional_history["ownership"]["Z"]["asset_id"] = str(account.account)
    with pytest.raises(PlanningRefused):
        propose(monkeypatch, plan, account)


def test_withholding_the_only_entry_clears_its_slot_and_funding(monkeypatch):
    plan, account = decision({"X": "8"}, "1200", {"Z": "60"})
    proposal = propose(monkeypatch, plan, account, collision=True)
    proof = proposal["issuer_admission"]
    assert proof["previous"] == {} and proof["omitted"] == {"A": str(account.assets["A"])}
    assert proof["withheld"][0]["conflict"] == "X"
    assert proposal["legs"] == [] and proposal["entry_slots"] == {}
    assert {"funding", "fractional_residuals"}.isdisjoint(proposal)


def test_resize_supersedes_the_previous_partial_purchase_budget(monkeypatch):
    plan, account = decision({"X": "2", "Z": "1"}, "1700", {"X": "45"}, target="0.55")
    proposal = propose(monkeypatch, plan, account)
    assert proposal["entry_slots"] == {"A": 7} and proposal["funding"] == rc1_posted.POLICY
    assert [(leg["symbol"], leg.get("notional")) for leg in proposal["legs"]] == [
        ("Z", None), ("A", "110"), ("BIL", "900"), ("X", "680")]
    assert proposal["legs"][3]["starting_shares"] == "2"
    assert proposal["issuer_admission"]["omitted"] == {}
    account.fractional_history["exposure"] = "0.55"
    with pytest.raises(PlanningRefused):
        propose(monkeypatch, plan, account)
