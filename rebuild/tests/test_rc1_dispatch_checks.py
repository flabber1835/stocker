"""Change the broker double between approved observations and order dispatch."""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import execution, paper_coordination, paper_morning, paper_open, postgres, rc1_approval
from stocker_batch import rc1_funding, rc1_paper_check as check, rc1_preview, rc1_reconcile, rc1_supervised, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import CLOSE, OPEN, evidence, journal, preview
from test_rc1_handoff import Broker
from test_rc1_progress import batch


@pytest.mark.parametrize("approved,latest,status,reason", [
    ("90", "110", "ACTIVE", "INSUFFICIENT_CASH"),
    ("110", "110.01", "ACTIVE", "RC1_ACCOUNT_DISCREPANCY"),
    ("110", "109.99", "ACTIVE", "RC1_ACCOUNT_DISCREPANCY"),
    ("110", "110", "SUSPENDED", "RC1_BROKER_EVIDENCE_INVALID"),
    ("100", "100", "ACTIVE", None),
])
def test_first_purchase_uses_approved_cash_and_last_account_read(
        journal, monkeypatch, approved, latest, status, reason):
    account = evidence().model_copy(update={"cash": Decimal(approved)})
    client = Broker(OPEN, account.assets, price=100, interrupt=None)
    client.account_id, client.cash = account.account, account.cash
    client.last_equity = str(account.prior_equity)
    saved = preview(account)
    monkeypatch.setattr(check, "_read", lambda *args: saved)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime(2026, 12, 9, 14, 31, tzinfo=timezone.utc))
    monkeypatch.setattr(v3_broker, "observe", lambda *args, **kwargs: client.snapshot())
    digest = saved["request_id"]
    rc1_approval.approve(journal, client, "planning", CLOSE, account, digest)
    execute = paper_open.execute_approved

    def dispatch(*args, **kwargs):
        client.cash, client.status = Decimal(latest), status
        return execute(*args, **kwargs)

    monkeypatch.setattr(paper_open, "execute_approved", dispatch)
    result = rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    if reason:
        assert result["status"] == "blocked" and result["reason"] == reason
        assert not client.accepted
        for table in (execution.INTENTS, paper_coordination.CLAIMS):
            assert not journal.execute(f"SELECT FROM {table}").fetchall()
    else:
        assert result["status"] == "verified" and client.cash == 0 and len(client.accepted) == 1


def two_buys(journal, cash):
    account = evidence()
    account = account.model_copy(update={"cash": Decimal(cash), "assets": {**account.assets, "A": UUID(int=2)}})
    proposal = preview(account)["proposal"]
    proposal["legs"].append(dict(symbol="A", asset_id=str(account.assets["A"]), starting_shares="0", notional="100"))
    selected = rc1_preview._compile(proposal, bind_account=True)
    postgres.save_result(journal, selected.saved["request_id"], selected.saved, target=OPEN, payload=proposal)
    key = paper_coordination.approve(journal, selected.saved, account.account, OPEN)
    client = Broker(OPEN, account.assets, price=100, interrupt=None)
    client.account_id, client.cash, client.last_equity = account.account, account.cash, str(account.prior_equity)
    return client, selected, key


@pytest.mark.parametrize("cash", ["199.99", "200"])
def test_replay_reserves_unattempted_fixed_purchases(journal, cash):
    _, selected, _ = two_buys(journal, cash)
    legs = {leg["symbol"]: leg for leg in selected.saved["proposal"]["legs"]}
    first = next(iter(selected.plan.buys))
    receipt = dict(cash_before=cash, status="unknown")
    args = selected, legs, {first: receipt}
    assert rc1_funding.funded_legs(*args, lookup_symbol=first) == legs
    for status in ("unknown", "reconciled"):
        if status == "reconciled":
            receipt.update(status=status, filled_shares="1", fill_price="100")
        if cash == "199.99":
            with pytest.raises(PaperReadBlocked, match="RC1_FUNDING_DISCREPANCY"):
                rc1_funding.funded_legs(*args)
        else:
            assert rc1_funding.funded_legs(*args) == legs


@pytest.mark.parametrize("cash,credit,reason,count", [
    ("199.99", "0", "INSUFFICIENT_CASH", 0),
    ("200", "0.01", "RC1_ACCOUNT_DISCREPANCY", 1),
    ("200", "0", None, 2),
])
def test_exact_purchases_reserve_the_suffix_and_use_actual_fill_cents(
        journal, monkeypatch, cash, credit, reason, count):
    client, selected, key = two_buys(journal, cash)
    request = client.request

    def fill(path, **kwargs):
        response = request(path, **kwargs)
        if kwargs.get("order", {}).get("symbol") == "BIL":
            # A full $100 order may settle at $99.99. The next balance must reflect that cent.
            response["filled_avg_price"] = "99.99"
            client.cash += Decimal("0.01") + Decimal(credit)
        return response

    monkeypatch.setattr(client, "request", fill)
    result = paper_open.execute_approved(journal, client, journal, OPEN, selected, key)
    if reason:
        assert result["status"] == "blocked" and result["reason"] == reason
    else:
        assert result["status"] == "reconciled" and result["orders"][1]["cash_before"] == "100.01"
        assert paper_open.execute_approved(journal, client, journal, OPEN, selected, key) == result
        args = journal, journal, selected, key, client.snapshot()
        rc1_reconcile._receipts(*args)
        # Even a sufficient pre-leg balance must reproduce the first fill's posted cents.
        journal.execute(f"""UPDATE {execution.INTENTS} SET result=result || '{{"cash_before":"100"}}'
                            WHERE security_id='A'""")
        with pytest.raises(PaperReadBlocked, match="RC1_FUNDING_DISCREPANCY"):
            rc1_reconcile._receipts(*args)
        # Now it matches the posted cents, but exceeds the remaining unrounded budget.
        journal.execute(f"""UPDATE {execution.INTENTS} SET result=result || '{{"fill_price":"100.004"}}'
                            WHERE security_id='BIL'""")
        with pytest.raises(PaperReadBlocked, match="RC1_FUNDING_DISCREPANCY"):
            rc1_reconcile._receipts(*args)
    assert len(client.accepted) == count
    for table in (execution.INTENTS, paper_coordination.CLAIMS):
        assert journal.execute(f"SELECT count(*) FROM {table}").fetchone() == (count,)


def test_reused_receipt_cannot_inflate_the_conservative_purchase_limit(journal, monkeypatch):
    client, selected, key = two_buys(journal, "200")
    request = client.request

    def fill(path, **kwargs):
        response = request(path, **kwargs)
        if kwargs.get("order", {}).get("symbol") == "BIL":
            response["filled_avg_price"] = "100.004"
        return response

    monkeypatch.setattr(client, "request", fill)
    args = journal, client, journal, OPEN, selected, key
    assert paper_open.execute_approved(*args)["reason"] == "INSUFFICIENT_CASH"
    assert client.cash == 100 and len(client.accepted) == 1
    journal.execute(f"""UPDATE {execution.INTENTS} SET result=result || '{{"cash_before":"200.01"}}'""")
    outcome = paper_open.execute_approved(*args)
    assert outcome["status"] == "blocked" and outcome["reason"] == "PAPER_APPROVED_INTENT_MISMATCH"
    assert len(client.accepted) == 1
    for table in (execution.INTENTS, paper_coordination.CLAIMS):
        assert journal.execute(f"SELECT count(*) FROM {table}").fetchone() == (1,)


@pytest.mark.parametrize("after_sale", [False, True])
@pytest.mark.parametrize("field,value,reason", [
    ("status", "SUSPENDED", "RC1_BROKER_EVIDENCE_INVALID"),
    ("last_equity", "2000.01", "RC1_EQUITY_DISCREPANCY"),
])
def test_last_read_blocks_changed_account_even_with_flags_clear(
        journal, monkeypatch, after_sale, field, value, reason):
    client, plan, key = batch(monkeypatch, journal)
    if after_sale:
        client.interrupt = 1
        with pytest.raises(SystemExit):
            paper_open.execute_approved(journal, client, journal, OPEN, plan, key, planning_dsn="planning")
    setattr(client, field, value)
    result = paper_open.execute_approved(journal, client, journal, OPEN, plan, key, planning_dsn="planning")
    assert result["status"] == "blocked" and result["reason"] == reason
    assert len(client.accepted) == len(client.lookups) == int(after_sale)
    for table in (execution.INTENTS, paper_coordination.CLAIMS):
        assert journal.execute(f"SELECT count(*) FROM {table}").fetchone() == (int(after_sale),)


@pytest.mark.parametrize("progress", [False, True])
@pytest.mark.parametrize("fault", ["first_status", "second_equity", "second_block"])
def test_each_pair_of_account_reads_must_match(progress, fault):
    account = evidence()
    client = Broker(OPEN, account.assets)
    client.account_id = account.account
    row = dict(id=account.account, currency="USD", cash="200", last_equity="200",
               status="ACTIVE", trading_blocked=False, account_blocked=False, trade_suspended_by_user=False)
    first = dict(row, status="SUSPENDED") if fault == "first_status" else row
    second = dict(row, last_equity="201") if fault == "second_equity" else row
    if fault == "second_block":
        second = dict(row, account_blocked=True)
    reads = iter([first, second])
    client.account = lambda model: model.model_validate(next(reads))
    client.request = Mock(side_effect=AssertionError)
    with pytest.raises(PaperReadBlocked, match="RC1_BROKER_EVIDENCE_INVALID|PAPER_ACCOUNT_TRADING_BLOCKED"):
        if progress:
            rc1_supervised._progress(None, client, account, None, None)
        else:
            check._observe(account, client)
    client.request.assert_not_called()
