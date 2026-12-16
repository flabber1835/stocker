from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from stocker_batch import execution, paper_morning, paper_orders, rc1_paper_check as check
from stocker_batch import rc1_supervised as supervised, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_progress import batch


def setup(monkeypatch, db, *, quiet=False):
    client, plan, _ = batch(monkeypatch, db, quiet=quiet)
    original = client.account

    def account(*args):
        if args == (check.Equity,):
            return check.Equity(id=client.account_id, currency="USD", last_equity="2000", cash=str(client.cash),
                                trading_blocked=False, account_blocked=False)
        return original(*args)

    monkeypatch.setattr(client, "account", account)
    monkeypatch.setattr(v3_broker, "observe", lambda *args: client.snapshot())
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime(2026, 12, 9, 14, 31, tzinfo=timezone.utc))
    return client, plan.saved["preview_digest"]


@pytest.mark.parametrize("interrupt", [1, 2])
def test_recover_by_lookup_only_then_verify(monkeypatch, journal, interrupt):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = interrupt

    def run(action):
        return supervised.run(journal, client, action, OPEN, digest, "planning" if action == "open" else None)

    with pytest.raises(SystemExit):
        run("open")
    assert len(client.accepted) == interrupt
    with pytest.raises(PaperReadBlocked, match=execution.ORDER_PENDING):
        run("open")
    with monkeypatch.context() as late:
        late.setattr(paper_morning, "utcnow", Mock(side_effect=AssertionError))
        original = client.request

        def lookup(path, **kwargs):
            assert path.startswith("/v2/orders:by_client_order_id?") and "order" not in kwargs
            return original(path, **kwargs)

        late.setattr(client, "request", lookup)
        oid = list(client.accepted)[-1]
        order = client.accepted.pop(oid)
        assert run("recover")["status"] == "unknown"
        client.accepted[oid] = order
        assert run("recover")["status"] == "reconciled"
        assert len(client.accepted) == interrupt and client.lookups == [oid]
        with pytest.raises(PaperReadBlocked, match="RC1_RECOVERY_INTENT_REQUIRED"):
            run("recover")
    if interrupt == 1:
        with pytest.raises(PaperReadBlocked, match="RC1_OPENING_INCOMPLETE"):
            run("verify")
    assert run("open") == run("verify") == run("open") == dict(status="verified", opening=str(OPEN), filled=2)
    assert len(client.accepted) == 2 and client.cash == Decimal(220)
    client.cash += 1
    with pytest.raises(PaperReadBlocked, match="RC1_FILL_DISCREPANCY"):
        run("verify")


@pytest.mark.parametrize("fault,reason", [
    ("early", "PAPER_MARKET_WINDOW_ELAPSED"), ("late", "PAPER_MARKET_WINDOW_ELAPSED"),
    ("timeout", "PAPER_MARKET_WINDOW_ELAPSED"), ("planning", "RC1_OPENING_HELD"),
    ("digest", "RC1_PREVIEW_DIGEST_MISMATCH"), ("publication", "RC1_PROPOSAL_CHANGED"),
    ("activity", "RC1_FILL_DISCREPANCY"), ("dispute", "RC1_OPENING_HELD"),
])
def test_preflight_refusals(monkeypatch, journal, fault, reason):
    client, digest = setup(monkeypatch, journal)
    if fault in {"early", "late"}:
        now = datetime(2026, 12, 9, 14, 29 if fault == "early" else 45, tzinfo=timezone.utc)
        monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
    if fault == "timeout":
        monkeypatch.setattr(paper_orders, "past_deadline", lambda _: True)
    if fault == "dispute":
        monkeypatch.setattr(supervised.disputes, "paper_held", lambda *args: True)
    if fault == "publication":
        monkeypatch.setattr(check, "_read", lambda *args: dict(request_id="changed"))
    if fault == "activity":
        monkeypatch.setattr(check, "verify_assets", lambda *args: setattr(client, "cash", Decimal(401)))
    with pytest.raises(PaperReadBlocked, match=reason):
        supervised.run(journal, client, "open", OPEN, "bad" if fault == "digest" else digest,
                       None if fault == "planning" else "planning")
    assert not client.accepted and not journal.execute(f"SELECT FROM {execution.INTENTS}").fetchall()


def test_quiet_day_requires_original_receipt(monkeypatch, journal):
    client, digest = setup(monkeypatch, journal, quiet=True)
    with pytest.raises(PaperReadBlocked):
        supervised.run(journal, client, "verify", OPEN, digest)
    result = supervised.run(journal, client, "open", OPEN, digest, "planning")
    assert result == dict(status="verified", opening=str(OPEN), filled=0)
    assert supervised.run(journal, client, "verify", OPEN, digest) == result
    assert not client.accepted


def test_delayed_account_evidence_does_not_imply_rejection(monkeypatch, journal):
    client, digest = setup(monkeypatch, journal)
    start = client.snapshot()
    with monkeypatch.context() as delayed:
        delayed.setattr(v3_broker, "observe", lambda *args: start)
        result = supervised.run(journal, client, "open", OPEN, digest, "planning")
        assert result == dict(status="unknown", reason="RC1_OPENING_VERIFICATION_REQUIRED")
    assert len(client.accepted) == 2
    assert supervised.run(journal, client, "verify", OPEN, digest)["status"] == "verified"
    assert len(client.accepted) == 2
