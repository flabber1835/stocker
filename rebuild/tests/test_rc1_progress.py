from dataclasses import replace
from decimal import Decimal
from uuid import UUID

import pytest

from stocker_batch import execution, paper_coordination as coord, paper_open, rc1_approval, rc1_paper_check
from stocker_batch import rc1_preview, rc1_reconcile, rc1_targets, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import CLOSE, OPEN, historical_baseline, journal
from test_rc1_handoff import Broker


def batch(monkeypatch, db, *, quiet=False):
    assets = {"A": UUID(int=7), "BIL": UUID(int=8)}
    client = Broker(OPEN, assets, price=100, interrupt=None)
    client.cash = Decimal(400)
    client.held = {"A": Decimal(16)}
    account = rc1_targets.Account(account=client.account_id, session=str(OPEN), cash="400", prior_equity="2000",
                                  balances={"A": "16"}, assets=assets, quotes={})
    legs = [dict(symbol="A", starting_shares="16", shares="7.2", retain="8.8", asset_id=str(assets["A"])),
            dict(symbol="BIL", starting_shares="0", notional="900", asset_id=str(assets["BIL"]))]
    proposal = dict(account=account.model_dump(mode="json"), session=str(OPEN), exposure="0.55",
                    request_id="a" * 64, plan_digest="b" * 64, legs=[] if quiet else legs)
    saved = rc1_preview._compile(proposal, bind_account=False).saved
    monkeypatch.setattr(rc1_paper_check, "_read", lambda *args: saved)
    monkeypatch.setattr(rc1_paper_check, "_observe", lambda *args: None)
    historical_baseline(monkeypatch, account)
    approved = rc1_approval.approve(db, client, "planning", CLOSE, account, saved["request_id"])
    key = approved["approval_id"]
    return client, rc1_approval.load(db, client.account_id, OPEN, key), key


def test_partial_execution_is_not_settlement(monkeypatch, journal):
    client, plan, approval = batch(monkeypatch, journal)
    with pytest.raises(PaperReadBlocked):
        preview = rc1_preview._compile(plan.saved["proposal"], bind_account=False)
        rc1_reconcile.progress(journal, preview, approval, client.snapshot())

    def verify(snapshot):
        return rc1_reconcile.progress(journal, plan, approval, snapshot)

    assert verify(client.snapshot()) == 0
    client.interrupt = 1
    with pytest.raises(SystemExit):
        paper_open.execute_approved(journal, client, journal, OPEN, plan, approval, planning_dsn="planning")
    with pytest.raises(PaperReadBlocked):
        verify(client.snapshot())
    # Only reconcile the one attempted sale.
    recovered = paper_open.execute_approved(journal, client, journal, OPEN, plan, approval,
                                           recovery_symbol="A", submission_deadline=0)
    assert recovered["status"] == "reconciled"
    current = client.snapshot()
    assert verify(current) == 1 and len(client.accepted) == 1
    assert client.cash == Decimal(1120) and client.held == {"A": Decimal("8.8")}
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile._receipts(journal, journal, plan, approval, current)
    fee = v3_broker.capture(OPEN, [dict(id="fee", activity_type="FEE", date=str(OPEN))])
    for damaged in (replace(current, activity=current.activity + fee),
                    replace(current, positions=()), replace(current, positions=current.positions * 2),
                    replace(current, cash=current.cash + Decimal("0.01")), replace(current, activity=()),
                    replace(current, activity=current.activity * 2)):
        with pytest.raises(PaperReadBlocked):
            verify(damaged)
    # A competing preflight must not coexist with this batch.
    with journal.transaction(force_rollback=True):
        execution.record_preflight(journal, OPEN, plan.saved["request_id"], {"status": "no_trade"})
        with pytest.raises(PaperReadBlocked):
            verify(current)
    paper_open.execute_approved(journal, client, journal, OPEN, plan, approval, planning_dsn="planning")
    assert verify(client.snapshot()) == 2 and len(client.accepted) == 2
    journal.execute(f"INSERT INTO {coord.CLAIMS} VALUES ('orphan',%s,%s)", (approval, UUID(int=33)))
    with pytest.raises(PaperReadBlocked):
        verify(client.snapshot())


def test_quiet_progress_does_not_create_a_receipt(monkeypatch, journal):
    client, selected, approval = batch(monkeypatch, journal, quiet=True)
    snapshot = client.snapshot()
    assert rc1_reconcile.progress(journal, selected, approval, snapshot) == 0
    assert not journal.execute(f"SELECT FROM {execution.PREFLIGHT}").fetchall()
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile._receipts(journal, journal, selected, approval, snapshot)
    result = paper_open.execute_approved(journal, client, journal, OPEN, selected, approval, planning_dsn="planning")
    assert result["status"] == "no_trade" and not client.accepted
    assert rc1_reconcile.progress(journal, selected, approval, snapshot) == 0
    journal.execute(f"UPDATE {execution.PREFLIGHT} SET result='{{}}'")
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile.progress(journal, selected, approval, snapshot)


def test_receipt_gap_stops_before_matching_later_trades(monkeypatch, journal):
    client, plan, approval = batch(monkeypatch, journal)
    # A later purchase receipt cannot stand in for the missing earlier disposal.
    class LaterOnly(dict):
        def __getitem__(self, key):
            raise AssertionError("read a receipt before proving its place in the batch")

    monkeypatch.setattr(rc1_reconcile, "_receipts", lambda *a, **kw: (LaterOnly(), LaterOnly(BIL={})))
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile.progress(journal, plan, approval, client.snapshot())
