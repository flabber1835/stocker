"""Only supervised purchases opening a new equity need current issuer evidence."""

from contextlib import nullcontext
from datetime import date
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import paper_buy, paper_open, rc1_admission, rc1_paper_check, rc1_preview
from stocker_batch.alpaca_paper import PaperPosition, PaperReadBlocked
from test_rc1_order_evidence import ASSET, OTHER, responses


DAY = date(2026, 12, 16)


def selected(monkeypatch, *, status="rc1_supervised", symbol="ABC", start="0", approved_asset=ASSET):
    leg = dict(symbol=symbol, notional="10", starting_shares=start, asset_id=ASSET)
    proposal = dict(session=str(DAY), legs=[leg],
                    account=dict(assets={symbol: approved_asset}, balances={}, cash="100", prior_equity="100"))
    preview = rc1_preview._compile(proposal, bind_account=False)
    monkeypatch.setattr(rc1_preview, "verified_legs", lambda *args: {symbol: leg})
    monkeypatch.setattr(rc1_paper_check, "planning_guard", lambda *args: nullcontext())
    if status == "rc1_supervised":
        return rc1_preview.supervised(preview.saved, DAY.replace(day=15))
    if status == "preview":
        return preview
    return paper_open.QualificationPlan(dict(status="planned", request_id="ordinary"), preview.plan, False, symbol)


@pytest.mark.parametrize("status,symbol,start,check,admit", [
    ("rc1_supervised", "ABC", "0.00", True, True),
    ("rc1_supervised", "ABC", "2", False, False),
    ("rc1_supervised", "BIL", "0", False, False),
    ("preview", "ABC", "0", False, False),
    ("planned", "ABC", "0", False, True),
])
def test_scope_of_final_issuer_check(monkeypatch, status, symbol, start, check, admit):
    plan = selected(monkeypatch, status=status, symbol=symbol, start=start)
    buy = Mock(return_value={"status": "reconciled"})
    monkeypatch.setattr(paper_open, "execute_planned_buy", buy)
    paper_open.execute_approved(Mock(), Mock(account_id=UUID(int=11)), Mock(), DAY, plan, "approval")
    assert buy.call_args.kwargs["new_position"] is admit
    assert buy.call_args.kwargs["proposal"] is (plan.saved["proposal"] if check else None)
    assert "proposal" not in buy.call_args.args[3]


@pytest.mark.parametrize("fault,reason", [
    ("issuer", "ISSUER_BLOCKED"),
    ("account", "PAPER_ASSET_ID_MISMATCH"),
    ("identity", "PAPER_ASSET_ID_MISMATCH"),
    ("alias", "PAPER_ASSET_ID_MISMATCH"),
    ("orders", "PAPER_OPEN_ORDERS_EXIST"),
])
def test_new_purchase_rechecks_fresh_positions_before_intent(monkeypatch, fault, reason):
    plan = selected(monkeypatch, approved_asset=OTHER if fault == "account" else ASSET)
    db, client = Mock(), Mock(account_id=UUID(int=11))
    db.execute.return_value.fetchone.return_value = None
    client.account.return_value = Mock(cash=Decimal(100), last_equity=Decimal(100),
                                       trading_blocked=False, account_blocked=False, trade_suspended_by_user=False)
    clock, asset = responses("09:32:00")
    client.request.side_effect = [None, clock, dict(asset, id=OTHER if fault == "identity" else ASSET)]
    positions = [PaperPosition(symbol="OLD", asset_id=ASSET if fault == "alias" else OTHER, side="long", qty="1")]
    client.positions.return_value = positions
    client.open_orders.return_value = [Mock()] if fault == "orders" else []
    check = Mock(side_effect=PaperReadBlocked("ISSUER_BLOCKED"))
    monkeypatch.setattr(rc1_admission, "check_positions", check)
    monkeypatch.setattr(paper_buy.disputes, "paper_held", lambda *args: False)
    monkeypatch.setattr(paper_buy, "outstanding_order_id", lambda *args: None)
    journal = Mock(side_effect=AssertionError)
    monkeypatch.setattr(paper_buy, "prepare_submission", journal)
    outcome = paper_open.execute_approved(db, client, Mock(), DAY, plan, "approval")
    assert outcome["status"] == "blocked" and outcome["reason"] == reason
    journal.assert_not_called()
    if fault == "issuer":
        check.assert_called_once_with(plan.saved["proposal"], "ABC", positions)
        client.positions.assert_called_once_with()
    else:
        check.assert_not_called()


def test_position_of_another_class_surfacing_after_approval_blocks_purchase(monkeypatch):
    proposal = selected(monkeypatch).saved["proposal"]
    proposal["account"]["assets"]["OLD"] = OTHER
    client = Mock()
    client.request.side_effect = responses("09:32:00") * 2
    client.open_orders.return_value = []
    other_class = PaperPosition(symbol="OLD", asset_id=OTHER, side="long", qty="1")
    client.positions.side_effect = [[], [other_class]]
    account = Mock(cash=Decimal(100), trading_blocked=False, account_blocked=False)
    issuers = {"ABC": "one", "OLD": "one"}
    monkeypatch.setattr(rc1_admission, "validate", lambda approved: issuers)

    def check():
        return paper_buy.check_new_order(client, account, DAY, "ABC", Decimal(10), new_position=True,
                                         starting="0", asset_id=ASSET, proposal=proposal)

    assert check() > 0
    with pytest.raises(PaperReadBlocked, match="RC1_ISSUER_ADMISSION_MISMATCH"):
        check()


@pytest.mark.parametrize("status", ["unknown", "reconciled"])
def test_committed_purchase_does_not_reopen_admission(monkeypatch, status):
    db, client = Mock(), Mock()
    intent = dict(plan_request_id="plan", client_order_id="order", security_id="ABC", notional="10",
                  starting_shares="0", asset_id=ASSET)
    saved = dict(intent, status=status)
    db.execute.return_value.fetchone.return_value = ("order", "ABC", Decimal(10), saved)
    check, settle = Mock(side_effect=AssertionError), Mock(return_value=saved)
    monkeypatch.setattr(rc1_admission, "check_positions", check)
    monkeypatch.setattr(paper_buy, "settle", settle)
    outcome = paper_buy.execute_planned_buy(db, client, DAY, intent, Mock(), bind_account=False,
                                            submission_deadline=0, new_position=True, proposal={})
    assert outcome is saved
    assert settle.call_count == int(status == "unknown")
    check.assert_not_called()
    client.positions.assert_not_called()
