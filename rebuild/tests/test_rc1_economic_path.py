"""Compare known interrupted outcomes to the same decisions at identical raw opens."""

from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch import paper_coordination, rc1_approval, rc1_residual, rc1_resolution, rc1_supervised
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.rc1_alignment_values import Opening, measure
from stocker_batch.rc1_targets import Account
from test_rc1_approval import OPEN, journal
from test_rc1_reviewed_resolution import review
from test_rc1_supervised import setup
from test_v3_allocation import book


def statement(day, stock, bills, cash, price):
    balances = {s: q for s, q in (("A", stock), ("BIL", bills)) if q}
    return Account(session=f"2026-12-{day:02d}", account=UUID(int=91), assets={"A": UUID(int=1), "BIL": UUID(int=2)},
                   balances=balances, cash=cash, prior_equity="2000", quotes={"A": price, "BIL": "100"})


def orders(start, exposure, *, resize=False, omitted=(), unfinished=None):
    plan = dict(shadow_book=book(entries=[]).model_dump(mode="json"), shadow_nav="1000",
                target_core_exposure=exposure)
    legs = rc1_residual.remaining(plan, start, {"A": D(100)}, start.balances, start.quotes,
                                   resize=resize, omitted=set(omitted), unfinished=unfinished or {})
    return {leg["security_id"]: leg | {"symbol": leg["security_id"]} for leg in legs}


def compare(start, exposure, legs, end, previous=None, *, resize=True, prior=None, permitted=None):
    proposal = dict(exposure=exposure, legs=list(legs.values()))
    if prior is not None:
        proposal.update(basis=dict(exposure=prior), recovery_resize=resize)
    allowed = legs if permitted is None else permitted
    return measure(Opening(start, start.quotes, proposal, allowed, end.cash, end.balances, False, resize), previous)


@pytest.mark.parametrize("exposure,baseline,interrupted,recovered,loss", [
    ("0.55", ("8.8", "9", "220"), ("16", None, "400"), ("9.24", "7.56", "184.8"), "144"),
    ("0.55", ("8.8", "9", "220"), ("15", None, "500"), ("9.35", "7.65", "187"), "124"),
    ("0", (None, "20", "0"), ("16", None, "400"), (None, "16.8", "0"), "320"),
    ("0", (None, "20", "0"), (None, None, "2000"), (None, "20", "0"), "0"),
])
def test_same_prices_recovery_only_restores_current_target(exposure, baseline, interrupted, recovered, loss):
    first = statement(8, "16", None, "400", "100")
    normal = statement(9, *baseline, "80")
    delayed = statement(9, *interrupted, "80")
    final = statement(10, *recovered, "80")
    intended = orders(first, exposure, resize=True)
    clean, baseline_state = compare(first, exposure, intended, normal)
    allowed = {"A": intended["A"]} if delayed.balances else intended
    missed, pending = compare(first, exposure, intended, delayed, permitted=allowed)
    assert clean["status"] == "aligned" and missed["gap_sessions"] == 1
    assert not orders(normal, exposure)
    clean, _ = compare(normal, exposure, {}, normal, baseline_state, resize=False)
    current = orders(delayed, exposure, resize=True)
    restored, state = compare(delayed, exposure, current, final, pending)
    assert restored["status"] == "aligned" and restored["sessions_to_alignment"] == 1
    assert D(restored["wealth_gap_usd"]) == -D(loss)
    assert D(clean["equity_usd"]["achieved"]) - D(restored["equity_usd"]["achieved"]) == D(loss)
    assert not orders(final, exposure)
    quiet, _ = compare(final, exposure, {}, final, state, resize=False)
    assert quiet["status"] == "aligned" and quiet["wealth_gap_usd"] == restored["wealth_gap_usd"]


def test_verified_zero_fill_reversal_resets_the_reference_without_resizing_actual_units():
    first = statement(8, "16", None, "400", "100")
    normal = statement(9, None, "20", "0", "80")
    delayed = statement(9, "16", None, "400", "80")
    intended = orders(first, "0", resize=True)
    _, clean = compare(first, "0", intended, normal)
    _, previous = compare(first, "0", intended, delayed, permitted={"A": intended["A"]})
    baseline, _ = compare(normal, "1", orders(normal, "1", resize=True), statement(10, "20", None, "400", "80"), clean)
    assert baseline["status"] == "aligned" and baseline["equity_usd"]["achieved"] == "2000"
    assert not orders(delayed, "1")
    final = statement(10, "16", None, "400", "80")
    restored, state = compare(delayed, "1", {}, final, previous, prior="0", resize=False)
    assert restored["status"] == "aligned" and restored["equity_usd"]["achieved"] == "1680"
    assert restored["sessions_to_alignment"] == 1 and restored["wealth_gap_usd"] == "-320"
    assert state.intended == state.permitted == {"A": D(16)}
    quiet, _ = compare(final, "1", {}, final, state, resize=False)
    assert quiet["status"] == "aligned" and quiet["wealth_gap_usd"] == "-320"
    unchanged, _ = compare(delayed, "0", {}, final, previous, prior="0", resize=False)
    assert unchanged["status"] == "gap" and unchanged["gap_sessions"] == 2


def test_missing_and_withheld_entries_are_distinct():
    absent = statement(9, None, None, "2000", "80")
    assert not orders(absent, "1", omitted={"A"})
    assert orders(absent, "1")["A"]["notional"] == "100"
    partial = statement(9, "0.6", None, "1940", "80")
    assert orders(partial, "1", unfinished={"A": D(40)})["A"]["notional"] == "40"


def test_unknown_sale_never_supplies_a_recovery_balance(journal, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 1
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    key = paper_coordination.find_session_approval(journal, client.account_id, OPEN).approval_id
    selected = rc1_approval.load(journal, client.account_id, OPEN, key)
    with pytest.raises(PaperReadBlocked):
        rc1_resolution.closing(journal, selected, key)
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "reconciled"
    with pytest.raises(PaperReadBlocked):
        rc1_resolution.closing(journal, selected, key)  # sale confirmed, missing BIL still unreviewed
    _, resolve = review(monkeypatch, journal, client, digest)
    assert resolve(unattempted=["BIL"])["status"] == "resolved"
    cash, held = rc1_resolution.closing(journal, selected, key)
    next_day = Account(account=client.account_id, session="2026-12-10", prior_equity="2000",
                       cash=str(cash), balances={s: str(q) for s, q in held.items()},
                       assets=client.assets, quotes={"A": "80", "BIL": "100"})
    current = orders(next_day, "0.55", resize=True)
    assert {s: D(leg["notional"]) for s, leg in current.items()} == {"A": D("98.56"), "BIL": D("820.80")}
    assert len(client.accepted) == 1
