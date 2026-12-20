"""Continuity between individually valid local PAPER generations."""

from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb
import pytest

from deploy import rc1_backup as local, rc1_database as database, rc1_files, rc1_retention, shadow_host
from stocker_batch import disputes, execution, paper_coordination as coord, paper_open
from stocker_batch import rc1_approval, rc1_paper_check, rc1_preview, rc1_supervised, rc1_targets
from test_rc1_approval import CLOSE, OPEN, journal
from test_rc1_backup import REV
from test_rc1_cash_history import CREDIT, VERIFIED, quiet_review
from test_rc1_posted_open import CashBroker
from test_rc1_paper_state import planning
from test_rc1_receipt_history import installation
from test_rc1_supervised import setup
from test_rc1_admission import common_catalog, reference


@pytest.fixture
def capture(journal, planning, tmp_path):
    def save():
        root = tmp_path / uuid4().hex
        root.mkdir(mode=0o700)
        with journal.transaction(), planning.transaction():
            account = str(journal.execute(f"SELECT account_id FROM {execution.PAPER_ACCOUNT}").fetchone()[0])
            paper = database._journal(journal, "paper", root, paper_account=account, planning=planning)
            shadow = database._journal(planning, "planning", root)
        return root, database.Snapshot(version="rc1-pg16-v2", account=str(UUID(int=12)), session=str(CLOSE),
                                       paper_account=account, journals=dict(paper=paper, planning=shadow))
    return save


def test_lookup_progress_and_automatic_reverification(capture, journal, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 2
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    unknown = capture()
    oid = list(client.accepted)[-1]
    final = client.accepted[oid]
    client.accepted[oid] = dict(final, status="partially_filled", filled_qty="1", filled_at=None)
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "unknown"
    working = capture()
    rc1_retention.verify_history(*unknown, *working)
    for fault in (dict(cash_before="999"), dict(broker_order_id=str(uuid4())), dict(filled_shares="1000000"),
                  dict(filled_shares="0.5"), dict(fill_price="99"),
                  dict(filled_shares="2", fill_price="49"), dict(filled_shares="2", fill_price="50")):
        with journal.transaction(force_rollback=True):
            journal.execute(f"UPDATE {execution.INTENTS} SET result=result || %s WHERE client_order_id=%s",
                            (Jsonb(fault), oid))
            with pytest.raises(ValueError):
                rc1_retention.verify_history(*working, *capture())
    with journal.transaction(force_rollback=True):
        journal.execute(f"UPDATE {execution.INTENTS} SET result=result || %s WHERE client_order_id=%s",
                        (Jsonb(dict(filled_shares="2", fill_price="50.01")), oid))
        rc1_retention.verify_history(*working, *capture())
    with journal.transaction(force_rollback=True):
        for table in (coord.CLAIMS, execution.INTENTS):
            journal.execute(f"DELETE FROM {table} WHERE client_order_id=%s", (oid,))
        truncated = capture()
        with pytest.raises(ValueError):
            rc1_retention.verify_history(*working, *truncated)
        rc1_retention.verify_history(*truncated, *working)
    client.accepted[oid] = final
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "reconciled"
    assert rc1_supervised.run(journal, client, "verify", OPEN, digest)["status"] == "verified"
    verified = capture()
    rc1_retention.verify_history(*working, *verified)
    with pytest.raises(ValueError):
        rc1_retention.verify_history(*verified, *working)
    journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=NULL")
    rc1_retention.verify_history(*verified, *capture())
    assert rc1_supervised.run(journal, client, "verify", OPEN, digest)["status"] == "verified"
    rc1_retention.verify_history(*verified, *capture())


def test_terminal_sale_waiting_for_positions_keeps_broker_evidence(capture, journal, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 1
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    order, = client.accepted.values()
    order.update(status="canceled", filled_qty="1", filled_at=None)
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "unknown"
    initial = capture()
    # A cancelled partial sale cannot have a completion time, even in a first backup.
    with journal.transaction(force_rollback=True):
        journal.execute(f"UPDATE {execution.INTENTS} SET result=result || %s", (Jsonb(dict(filled_at=client.timestamp)),))
        with pytest.raises(ValueError, match="Inconsistent RC1 PAPER history"):
            capture()
    for change in (dict(broker_status="expired"), dict(filled_shares="2")):
        with journal.transaction(force_rollback=True):
            journal.execute(f"UPDATE {execution.INTENTS} SET result=result || %s", (Jsonb(change),))
            altered = capture()
            with pytest.raises(ValueError):
                rc1_retention.verify_history(*initial, *altered)
    client.held["A"] = Decimal(15)
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "partial"
    rc1_retention.verify_history(*initial, *capture())


@pytest.mark.parametrize("status", ["replaced", "pending_replace"])
def test_recorded_replacement_cannot_be_cleared_by_a_fill(capture, journal, monkeypatch, status):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 1
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    order, = client.accepted.values()
    # Older journals could save the broker replacement status as UNKNOWN.
    with journal.transaction(force_rollback=True):
        prior = dict(broker_status=status, broker_order_id=order["id"])
        journal.execute(f"UPDATE {execution.INTENTS} SET result=result || %s", (Jsonb(prior),))
        replaced = capture()
        result = rc1_supervised.run(journal, client, "recover", OPEN, digest)
        assert result["status"] == "unknown" and capture()[1] == replaced[1]
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "reconciled"
    filled = capture()
    with pytest.raises(ValueError):
        rc1_retention.verify_history(*replaced, *filled)


def test_manual_verification_and_disputes_are_permanent(capture, journal, monkeypatch):
    resolve = quiet_review(journal, monkeypatch, OPEN, "200")
    unverified = capture()
    assert resolve(CREDIT) == VERIFIED
    key, = journal.execute(f"SELECT plan_request_id FROM {coord.APPROVALS}").fetchone()
    with journal.transaction():
        disputes.record(journal, OPEN, key, "other", {"report": "held"})
    pending = capture()
    rc1_retention.verify_history(*unverified, *pending)
    assert disputes.review(journal, key, "other", "confirm-original", "evidence", paper=True)["status"] == "reviewed"
    reviewed = capture()
    rc1_retention.verify_history(*pending, *reviewed)
    for change in (f"UPDATE {coord.APPROVALS} SET rc1_verified_at=rc1_verified_at + interval '1 second'",
                   f"UPDATE {coord.APPROVALS} SET rc1_review=NULL,rc1_cash_digest=NULL",
                   f"UPDATE {disputes.DISPUTES} SET evidence='different'"):
        with journal.transaction(force_rollback=True):
            journal.execute(change)
            changed = capture()
            with pytest.raises(ValueError):
                rc1_retention.verify_history(*reviewed, *changed)
    path, snapshot = reviewed
    with pytest.raises(ValueError):
        rc1_retention.verify_history(*reviewed, path, snapshot.model_copy(update=dict(paper_account=str(uuid4()))))


def test_daily_backup_protects_interrupted_paper_history(common_catalog, installation, monkeypatch):
    pg, state, r = installation
    dsn = shadow_host.settings(state / "paper.env")["STOCKER_PAPER_DSN"]
    empty = local.backup(pg, state, REV, r.day)
    assets = {ticker: UUID(sid) for sid, ticker in r.plan["action_tickers"].items()} | {"BIL": UUID(int=900)}
    from datetime import datetime
    from stocker_batch import paper_morning

    client = CashBroker(OPEN, assets, price=100, interrupt=1)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(client.timestamp))
    client.cash = Decimal(125000)
    client.last_equity = "125000"
    account = rc1_targets.Account(account=client.account_id, session=str(OPEN), cash="125000", prior_equity="125000",
                                  assets=assets, balances={}, quotes={}, price_session=str(CLOSE))
    monkeypatch.setattr(rc1_paper_check, "_observe", Mock())
    reference(monkeypatch, assets, r.now())
    with psycopg.connect(dsn, autocommit=True) as db:
        preview, _ = rc1_preview._current(r.db, CLOSE, account)
        account = rc1_targets.Account.model_validate(preview["proposal"]["account"])
        key = rc1_approval.approve(db, client, r.dsn, CLOSE, account, preview["request_id"])["approval_id"]
        selected = rc1_approval.load(db, client.account_id, OPEN, key)
        with pytest.raises(SystemExit):
            paper_open.execute_approved(db, client, db, OPEN, selected, key, planning_dsn=r.dsn,
                                        submission_deadline=rc1_supervised._deadline(OPEN))
        result = local.backup(pg, state, REV, r.day)
        assert result == local.backup(pg, state, REV, r.day) and result != empty
        assert str(client.account_id) not in str(result)
        folder = state / "backups"
        saved = folder / f"{r.day}-{result['sha256']}"
        assert list(folder.iterdir()) == [saved]
        assert rc1_files.verify(saved, REV, result["sha256"]).database.paper_account == str(client.account_id)
        new = state.parent / "copy"
        assert local.restore(pg, saved, REV, result["sha256"], new)["status"] == "restored-stopped"
        with database._temporary(pg, new), database._local(new, "paper", reading=True) as restored:
            assert execution.outstanding_order_id(restored, "") == next(iter(client.accepted))
            assert restored.execute("SHOW default_transaction_read_only").fetchone() == ("on",)
        # Both replacement sources still pass their own isolated restore.
        db.execute(f"UPDATE {coord.CLAIMS} SET owner=gen_random_uuid()")
        with pytest.raises(ValueError):
            local.backup(pg, state, REV, r.day)
        with db.transaction():
            for table in reversed(database.TABLES["paper"]):
                db.execute(f"DELETE FROM {table}")
        with pytest.raises(ValueError):
            local.backup(pg, state, REV, r.day)
        assert list(folder.iterdir()) == [saved] and len(client.accepted) == 1
