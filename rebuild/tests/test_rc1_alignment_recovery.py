"""Report omitted purchases and old positions without planning a trade."""

from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from unittest.mock import MagicMock, Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_account_basis, rc1_alignment, rc1_alignment_page
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.rc1_alignment import _prices
from stocker_batch.rc1_alignment_values import Incomplete, Opening, measure
from test_rc1_alignment import sample
from test_rc1_approval import CLOSE, OPEN


@pytest.mark.parametrize("omitted,reason", [(False, "stop"), (True, "review")])
def test_never_held_repair_exit_marks_the_last_gap_before_retiring_both_views(monkeypatch, omitted, reason):
    first = sample(withheld=omitted)
    second = sample(buys=None, omitted=True) if omitted else sample()
    start = first.account.model_copy(update={"session": date(2026, 12, 7)})
    _, previous = measure(replace(first, account=start), None)
    _, previous = measure(replace(second, account=second.account.model_copy(update={"session": CLOSE})), previous)
    assert previous.intended == {"A": D(1)}
    assert previous.permitted == ({} if omitted else previous.intended)

    # No shares were ever acquired. The repair requests no sale.
    account = sample(price="110", buys=None).account.model_copy(update={"recover_from": CLOSE})
    db, planning, shadow = MagicMock(), Mock(), UUID(int=88)
    db.execute.return_value.fetchone.return_value = ("key", True, None)
    planning.execute.return_value.fetchone.return_value = (shadow, "request", "digest")
    proposal = dict(account=account.model_dump(mode="json"), request_id="request", plan_digest="digest",
                    exposure="1", legs=[], recovery_resize=False,
                    basis=dict(exposure="1", omitted=second.proposal["issuer_admission"]["omitted"]))
    selected = Mock(saved=dict(proposal=proposal, request_id="paper", reviewed_close=str(CLOSE), preview_digest="p"))
    monkeypatch.setattr(rc1_alignment.rc1_approval, "load", lambda *a: selected)
    monkeypatch.setattr(rc1_alignment.rc1_resolution, "closing", lambda *a: (D(1000), {}))
    monkeypatch.setattr(rc1_alignment.disputes, "held", lambda *a: False)
    monkeypatch.setattr(rc1_account_basis, "_verified", lambda *a: (proposal["basis"], None, None))
    holding = dict(security_id=str(account.assets["A"]), exit_reason=reason)
    monkeypatch.setattr(rc1_alignment.v3_cycle, "approved", lambda *a: dict(
        source="historical", action_account=str(shadow), action_tickers={holding["security_id"]: "A"},
        shadow_book=dict(holdings=[holding]), close_session=str(CLOSE), target_core_exposure="1", resize_snapshot=None))

    def repair():
        return rc1_alignment._opening(db, planning, account.account, OPEN, CLOSE, None, {})[0]

    opening = repair()
    item, retired = measure(opening, previous)
    assert item["stocks"]["usd"] == dict(intended="0", permitted="0", achieved="0")
    assert retired.intended == retired.permitted == {} and proposal["legs"] == []
    assert item["equity_usd"] == dict(intended="1010", permitted="1000" if omitted else "1010", achieved="1000")
    assert item["wealth_gap_usd"] == "-10" and item["positions"][-1]["gap_usd"] == "-10"

    quotes = {"BIL": D(100)}
    quiet = sample(buys=None)
    later = quiet.account.model_copy(update=dict(session=date(2026, 12, 10), assets={"BIL": account.assets["BIL"]},
                                                quotes=quotes))
    following, _ = measure(replace(quiet, account=later, prices=quotes), retired)
    assert following["wealth_gap_usd"] == "-10" and following["equity_usd"] == item["equity_usd"]
    unknown, _ = measure(opening, replace(previous, wealth_gap=None))
    assert unknown["wealth_gap_usd"] is None
    changed = account.model_copy(update={"assets": account.assets | {"A": UUID(int=17)}})
    with pytest.raises(Incomplete, match="ACCOUNT_CONTINUITY_UNKNOWN"):
        measure(replace(opening, account=changed), previous)
    with pytest.raises(Incomplete, match="REFERENCE_MARK_MISSING"):
        measure(replace(opening, prices=quotes), previous)
    holding["exit_reason"] = None
    _, continued = measure(repair(), previous)
    assert continued.intended == previous.intended and continued.permitted == previous.permitted
    with pytest.raises(Incomplete, match="REFERENCE_MARK_MISSING"):
        measure(replace(quiet, account=later, prices=quotes), continued)


def test_priced_reduction_requires_the_previous_verified_opening(monkeypatch):
    account = sample(before={"A": "10"}, earlier="0").account.model_copy(update={"reduce_only": True})
    db, planning, shadow = MagicMock(), Mock(), UUID(int=88)
    db.execute.return_value.fetchone.return_value = ("key", True, None)
    planning.execute.return_value.fetchone.return_value = (shadow, "request", "digest")
    leg = dict(symbol="A", shares="10", retain="0", asset_id=str(account.assets["A"]), starting_shares="10")
    proposal = dict(account=account.model_dump(mode="json"), request_id="request", plan_digest="digest",
                    exposure="0", legs=[leg], basis=dict(exposure="1"))
    selected = Mock(saved=dict(proposal=proposal, request_id="paper", reviewed_close=str(CLOSE), preview_digest="p"))
    monkeypatch.setattr(rc1_alignment.rc1_approval, "load", lambda *a: selected)
    monkeypatch.setattr(rc1_alignment.rc1_resolution, "closing", lambda *a: (D(1000), {}))
    monkeypatch.setattr(rc1_alignment.disputes, "held", lambda *a: False)
    monkeypatch.setattr(rc1_alignment.v3_cycle, "approved", lambda *a: dict(
        source="historical", action_account=str(shadow), action_tickers={"asset": "A"},
        close_session=str(CLOSE), target_core_exposure="0", resize_snapshot="frozen", shadow_book=dict(holdings=[])))
    prior = Mock(return_value=(proposal["basis"], None, None))
    monkeypatch.setattr(rc1_account_basis, "_verified", prior)
    args = db, planning, account.account, OPEN, CLOSE, None
    scope = {}
    rc1_alignment._opening(*args, scope)
    prior.assert_called_once_with(db, account.model_copy(update={"recover_from": CLOSE}))
    assert scope == {"reduce_only": True}
    prior.side_effect = PaperReadBlocked("RC1_RESOLUTION_UNCONFIRMED")
    with pytest.raises(Incomplete, match="RECOVERY_BASIS_UNCONFIRMED"):
        rc1_alignment._opening(*args, {})


def test_reduction_achieves_the_permitted_exit_but_omits_the_bill_allocation():
    account = sample(before={"A": "10"}, earlier="0").account
    exit_leg = dict(symbol="A", shares="10", retain="0", asset_id=str(account.assets["A"]), starting_shares="10")
    bill = dict(symbol="BIL", asset_id=str(account.assets["BIL"]), starting_shares="0",
                notional="1000", reason="supervised_reductions_only")
    proposal = dict(account=dict(reduce_only=True), exposure="0", legs=[exit_leg], deferred_buys=[bill])
    opening = Opening(account, account.quotes, proposal, {"A": exit_leg}, D(1000), {}, False, True)
    item, _ = measure(opening, None)
    assert item["status"] == "gap" and item["stocks"]["gap_usd"] == "0"
    stock, bills, cash = item["positions"]
    assert stock["usd"] == dict(intended="0", permitted="0", achieved="0")
    assert bills["usd"] == dict(intended="1000", permitted="0", achieved="0")
    assert bills["reason"] == "reduction only" and bills["gap_pp"] == "-100"
    assert cash["gap_pp"] == "100"
    for change in (dict(asset_id=str(UUID(int=44))), dict(starting_shares="1"), dict(notional=None)):
        with pytest.raises(Incomplete, match="DEFERRED"):
            measure(replace(opening, proposal=proposal | dict(deferred_buys=[bill | change])), None)


def test_recovery_requires_complete_approved_prices_including_the_obsolete_position():
    account = sample(before={"A": "10"}, earlier="0").account
    old = dict(symbol="A", shares="10", retain="0", asset_id=str(account.assets["A"]), starting_shares="10")
    plan = dict(action_tickers={}, resize_snapshot=None)
    repair = dict(account=dict(recover_from="2026-12-08"), legs=[old])
    assert _prices(None, account, plan, repair, None) == (account.quotes, "approval")
    for changed in (dict(legs=[]), dict(account={}), dict(legs=[old | dict(retain="1")]),
                    dict(legs=[old | dict(asset_id=str(UUID(int=5)))]), dict(legs=[old | dict(shares="9")])):
        with pytest.raises(Incomplete, match="ASSET_SCOPE"):
            _prices(None, account, plan, repair | changed, None)
    for quotes in ({"BIL": D(100)}, account.quotes | {"foreign": D(1)}):
        with pytest.raises(Incomplete, match="RECOVERY_MARKS"):
            _prices(None, account.model_copy(update={"quotes": quotes}), plan, repair, None)


def test_report_started_on_recovery_cannot_infer_wealth_or_hide_prior_scopes(monkeypatch):
    opening = sample(buys=None)
    db, planning = Mock(), Mock()
    db.execute.return_value.fetchall.return_value = [(opening.account.account,)]
    planning.execute.return_value.fetchone.return_value = (False,)
    monkeypatch.setattr(rc1_alignment.coord, "dedicated", lambda db: True)

    def read(db, planning, paper, day, close, identities, scope):
        if day.day == 9:
            scope["recover_from"] = "2026-12-07"
        elif day.day == 10:
            scope["reduce_only"] = True
            raise Incomplete("OPENING_MARKS_MISSING")
        dated = replace(opening, account=opening.account.model_copy(update={"session": day}))
        return dated, dict(price_source="approval"), identities

    monkeypatch.setattr(rc1_alignment, "_opening", read)
    result = rc1_alignment._series(db, planning, date(2026, 12, 9), date(2026, 12, 11))
    recovery, reduction, quiet = result["sessions"]
    assert result["unmeasured"] == 1 and recovery["basis"] == "restarted"
    assert recovery["wealth_gap_usd"] is None and recovery["sessions_to_alignment"] is None
    assert reduction["reduce_only"] and reduction["reason"] == "OPENING_MARKS_MISSING"
    assert quiet["wealth_gap_usd"] is None and quiet["basis"] == "restarted"
    page = rc1_alignment_page.section(result)
    assert "Recovery from 2026-12-07" in page and "Supervised reduction" in page
