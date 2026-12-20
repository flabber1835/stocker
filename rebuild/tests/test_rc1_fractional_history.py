"""Recover approved fractional budgets from a disposable, read-only journal snapshot."""

from copy import deepcopy
from decimal import Decimal as D, localcontext
from types import SimpleNamespace
from uuid import UUID

from psycopg.types.json import Jsonb
import pytest

from stocker_batch import execution, postgres, rc1_fractional_history as history, rc1_posted
from test_rc1_approval import OPEN, journal

KEY = "a" * 64
APPROVAL = KEY + "." + "b" * 64


def selection(buys, residuals=None):
    owners = {}
    for slot, name in enumerate(("A", "B", "C", "BIL")):
        episodes = [] if name == "BIL" else [dict(slot=slot, issuer_id=name, entry_session=str(OPEN))]
        owners[name] = dict(security_id="BIL" if name == "BIL" else f"sid-{slot}",
                            asset_id=str(UUID(int=slot + 1)), episodes=episodes)
    account = dict(assets={name: owner["asset_id"] for name, owner in owners.items()})
    proposal = dict(exposure="0.55", account=account, ownership=owners)
    if buys:
        proposal["funding"] = rc1_posted.POLICY
    if residuals is not None:
        proposal["fractional_residuals"] = residuals
    plan = execution.OpeningPlan(target_session=str(OPEN), buys=buys, exits={})
    return SimpleNamespace(plan=plan, saved=dict(request_id=KEY, proposal=proposal))


def receipt(selected, **changes):
    return dict(security_id="A", asset_id=selected.saved["proposal"]["account"]["assets"]["A"],
                plan_approval_id=APPROVAL, plan_request_id=KEY, approved_notional="30", notional="10",
                status="reconciled", broker_status="filled", filled_shares="0.25",
                fill_price="40.000004") | changes


def test_posted_cost_and_untouched_zero_budgets_survive_an_ordinary_close(journal):
    selected = selection({"A": "30", "B": "1.99", "BIL": "40"}, {"C": "0"})
    saved = deepcopy(selected.saved)
    postgres.save_result(journal, KEY, saved, target=OPEN, payload=saved["proposal"])
    journal.execute(f"""
        INSERT INTO {execution.INTENTS} (client_order_id, plan_request_id, security_id, notional, kind, result)
        VALUES ('one', %s, 'A', 10, 'paper_entry', %s)
    """, (KEY, Jsonb(receipt(selected))))
    journal.read_only = True
    with localcontext() as ctx:
        ctx.prec = 3
        actual = history.evidence(journal, selected, APPROVAL)
    owners = saved["proposal"]["ownership"]
    assert actual == dict(approval_id=APPROVAL, exposure="0.55", ownership=owners,
                          remaining={"A": "18.99", "B": "1.99", "C": "0", "BIL": "40"})
    assert history.carried(actual, owners, D(".55")) == {
        "sid-0": D("18.99"), "sid-1": D("1.99"), "sid-2": D(0), "BIL": D(40)}
    assert history.carried(actual, owners, "1") == {}
    after_exit = dict(owners)
    del after_exit["B"]
    assert history.carried(actual, after_exit, "0.55") == {"sid-0": D("18.99"), "sid-2": D(0), "BIL": D(40)}
    assert history.evidence(journal, selected, APPROVAL) == actual and selected.saved == saved
    assert journal.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (1,)


class Rows:
    def __init__(self, *results):
        self.rows = [("A", row) for row in results]

    def execute(self, sql, params):
        assert params == (KEY,) and "paper_entry" in sql
        return self.rows


def test_legacy_complete_and_residual_only_have_distinct_meanings():
    selected = selection({"A": "30"})
    full = receipt(selected, filled_shares="1", fill_price="29", notional="29")
    assert history.evidence(Rows(full), selected, APPROVAL) is None
    assert history.evidence(Rows(), selected, APPROVAL)["remaining"] == {"A": "30"}
    partial = receipt(selected, status="partial", broker_status="canceled", fill_price="12")
    assert history.evidence(Rows(partial), selected, APPROVAL)["remaining"] == {"A": "26"}
    del selected.saved["proposal"]["ownership"]
    selected.saved["proposal"]["funding"] = "posted-sales-v1"
    assert history.evidence(None, selected, APPROVAL) is None
    del selected.saved["proposal"]["funding"]
    assert history.evidence(None, selected, APPROVAL) is None
    assert history.carried(None, {}, "0.55") == {}
    zero = selection({}, {"C": "0"})
    record = history.evidence(Rows(), zero, APPROVAL)
    assert history.carried(record, zero.saved["proposal"]["ownership"], "0.55") == {"sid-2": D(0)}


def test_zero_residual_can_accompany_an_exit_to_a_rounded_zero_target():
    selected = selection({}, {"C": "0"})
    selected.plan.exits["C"] = D(4)
    selected.saved["proposal"]["legs"] = [dict(symbol="C", shares="4", retain="0")]
    assert history.evidence(Rows(), selected, APPROVAL)["remaining"] == {"C": "0"}
    selected.saved["proposal"]["legs"][0]["retain"] = "1"
    with pytest.raises(ValueError):
        history.evidence(Rows(), selected, APPROVAL)


def test_missing_fractional_policy_is_not_legacy():
    selected = selection({"A": "30"})
    del selected.saved["proposal"]["funding"]
    with pytest.raises(ValueError):
        history.evidence(Rows(), selected, APPROVAL)


@pytest.mark.parametrize("change", [
    {"plan_approval_id": "other"}, {"plan_request_id": "other"}, {"asset_id": "different"},
    {"approved_notional": "29"}, {"status": "unknown"}, {"security_id": "B"},
    {"fill_price": "39"}, {"filled_shares": None}, {"fill_price": "NaN"},
])
def test_unrelated_or_unresolved_receipts_cannot_supply_dollars(change):
    selected = selection({"A": "30"})
    with pytest.raises(ValueError):
        history.evidence(Rows(receipt(selected, **change)), selected, APPROVAL)


@pytest.mark.parametrize("change", [
    {"ownership": {}}, {"fractional_residuals": {"A": "0"}}, {"fractional_residuals": {"C": "1"}},
    {"fractional_residuals": {"X": "0"}}, {"issuer_admission": {"omitted": {"A": "id"}}},
    {"account": {}}, {"funding": "unsupported"}, {"exposure": "0"}, {"issuer_admission": {}},
])
def test_incomplete_proposal_cannot_authorize_a_retry(change):
    selected = selection({"A": "30"})
    selected.saved["proposal"].update(change)
    with pytest.raises(ValueError):
        history.evidence(Rows(), selected, APPROVAL)


def test_duplicate_proof_and_broken_carry_are_not_empty_evidence():
    selected = selection({"A": "30"})
    row = receipt(selected)
    with pytest.raises(ValueError):
        history.evidence(Rows(row, row), selected, APPROVAL)
    record = history.evidence(Rows(row), selected, APPROVAL)
    for change in ({"approval_id": ""}, {"remaining": {}}, {"remaining": {"A": "1.001"}},
                   {"remaining": {"A": 1}}, {"remaining": {"Z": "1"}}, {"ownership": None}):
        with pytest.raises(ValueError):
            history.carried(record | change, record["ownership"], "0.55")
