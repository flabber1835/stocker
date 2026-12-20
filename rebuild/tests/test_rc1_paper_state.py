"""Private RC1 PAPER snapshots, using only the existing synthetic broker."""

from decimal import Decimal
import os
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
import pytest

from deploy import provision, rc1_database as portable, shadow_host
from stocker_batch import disputes, execution, paper_coordination as coord, paper_sell, postgres
from stocker_batch import paper_orders, rc1_approval, rc1_budget, rc1_paper_check, rc1_supervised
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import CLOSE, OPEN, journal
from test_rc1_cash_history import CREDIT, VERIFIED, quiet_review
from test_rc1_database import build
from test_rc1_reviewed_resolution import review
from test_rc1_supervised import setup


def publication(db, shadow):
    key = "a" * 64
    postgres.save_result(db, key, dict(status="projected"), target=OPEN, payload={})
    db.execute("INSERT INTO stocker_rebuild.rc1_publication VALUES (%s,%s,%s,2000,%s,%s)",
               (CLOSE, b"capture", shadow, key, "b" * 64))


@pytest.fixture
def planning(disposable_databases):
    with psycopg.connect(disposable_databases(), autocommit=True) as db:
        build(db, "planning")
        publication(db, UUID(int=12))
        yield db


def planning_dsn(planning):
    # Connection.info.dsn intentionally omits the password used by the CI service.
    return psycopg.conninfo.make_conninfo(os.environ["STOCKER_TEST_DATABASE_URL"], dbname=planning.info.dbname)


def snapshot_reader(journal, planning, account):
    def capture():
        with journal.transaction():
            return portable._journal(journal, "paper", paper_account=str(account), planning=planning)

    return capture


def test_backup_rejects_reused_broker_order(journal, planning, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    capture = snapshot_reader(journal, planning, client.account_id)
    assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "verified"
    original = capture()
    with journal.transaction(force_rollback=True):
        journal.execute(f"""UPDATE {execution.INTENTS} SET result=result || jsonb_build_object('broker_order_id',
            (SELECT result->>'broker_order_id' FROM {execution.INTENTS} WHERE kind='paper_exit'))
            WHERE kind='paper_entry'""")
        with pytest.raises(ValueError, match="Inconsistent RC1 PAPER history"):
            capture()
    assert capture() == original


@pytest.mark.parametrize("attempt", [1, 2])
def test_backup_enforces_fill_limits_without_settling_unknown(journal, planning, monkeypatch, attempt):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = attempt
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    oid = list(client.accepted)[-1]
    client.accepted[oid].update(status="partially_filled", filled_qty="1", filled_at=None)
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "unknown"
    capture = snapshot_reader(journal, planning, client.account_id)
    with journal.transaction(force_rollback=True):
        journal.execute(f"""UPDATE {execution.INTENTS} SET result=result || '{{"filled_shares":"1000000"}}'
                            WHERE client_order_id=%s""", (oid,))
        with pytest.raises(ValueError, match="Inconsistent RC1 PAPER history"):
            capture()
    assert capture().tables[execution.INTENTS].rows == attempt
    assert execution.outstanding_order_id(journal, "") == oid


@pytest.mark.parametrize("attempt", [1, 2])
def test_unknown_receipt_cannot_contradict_acknowledged_fill(journal, planning, monkeypatch, attempt):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = attempt
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    oid = list(client.accepted)[-1]
    capture = snapshot_reader(journal, planning, client.account_id)
    assert capture().tables[execution.INTENTS].rows == attempt  # No acknowledgement.
    client.accepted[oid].update(status="partially_filled", filled_qty="1", filled_at=None)
    result = rc1_supervised.run(journal, client, "recover", OPEN, digest)
    assert result["status"] == "unknown" and result["filled_shares"] == "1"
    original = capture()
    missing = {k: v for k, v in result.items() if k not in {"filled_shares", "fill_price"}}
    for damaged in (missing, dict(missing, broker_status="filled"), dict(result, broker_status="rejected"),
                    dict(result, filled_at=client.timestamp)):
        with journal.transaction(force_rollback=True):
            journal.execute(f"UPDATE {execution.INTENTS} SET result=%s WHERE client_order_id=%s", (Jsonb(damaged), oid))
            with pytest.raises(ValueError, match="Inconsistent RC1 PAPER history"):
                capture()
    assert capture() == original and execution.outstanding_order_id(journal, "") == oid


def test_full_sale_waiting_on_position_requires_session_time(journal, planning, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 1
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    with monkeypatch.context() as offline:
        offline.setattr(paper_sell, "position_shares", Mock(side_effect=PaperReadBlocked("POSITION_UNAVAILABLE")))
        pending = rc1_supervised.run(journal, client, "recover", OPEN, digest)
    assert pending["status"] == "unknown" and pending["broker_status"] == "filled"
    capture = snapshot_reader(journal, planning, client.account_id)
    original = capture()
    missing = {k: v for k, v in pending.items() if k != "filled_at"}
    for damaged in (missing, dict(missing, filled_at=f"{CLOSE}T09:33:00-05:00")):
        with journal.transaction(force_rollback=True):
            journal.execute(f"UPDATE {execution.INTENTS} SET result=%s WHERE client_order_id=%s",
                            (Jsonb(damaged), pending["client_order_id"]))
            with pytest.raises(ValueError, match="Inconsistent RC1 PAPER history"):
                capture()
    assert capture() == original and execution.outstanding_order_id(journal, "") == pending["client_order_id"]


def test_first_backup_checks_each_attempt_and_approval(journal, planning, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    capture = snapshot_reader(journal, planning, client.account_id)
    portable._schema(journal, "paper")
    with journal.transaction(force_rollback=True):
        journal.execute("CREATE SCHEMA stocker_sim")
        with pytest.raises(ValueError):
            portable._schema(journal, "paper")
    assert capture().tables[coord.APPROVALS].rows == 1
    client.interrupt = 2
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    assert capture().tables[coord.CLAIMS].rows == 2
    with planning.transaction(force_rollback=True):
        planning.execute("UPDATE stocker_rebuild.rc1_publication SET plan_digest='different'")
        with pytest.raises(ValueError):
            capture()
    for damage in (
        f"UPDATE {execution.PAPER_ACCOUNT} SET account_id=gen_random_uuid()",
        f"UPDATE {coord.APPROVALS} SET account_id=gen_random_uuid()",
        f"UPDATE {coord.APPROVALS} SET nonce=gen_random_uuid()",
        f"UPDATE {coord.APPROVALS} SET rc1_verified_at=now()",
        f"UPDATE {coord.APPROVALS} SET rc1_verified_at='infinity'",
        f"INSERT INTO {postgres.TABLE} (request_id,result) VALUES ('generic','{{}}')",
        f"UPDATE {postgres.TABLE} SET frozen_input=frozen_input-'legs'",
        f"UPDATE {execution.INTENTS} SET shares=shares+1 WHERE kind='paper_exit'",
        f"UPDATE {execution.INTENTS} SET result=result-'asset_id'",
        f"UPDATE {execution.INTENTS} SET result=result-'cash_before' WHERE kind='paper_entry'",
        f"""UPDATE {execution.INTENTS} SET result=result || '{{"cash_before":"899.99"}}' WHERE kind='paper_entry'""",
        f"""UPDATE {execution.INTENTS} SET result=result || '{{"cash_before":"1120.01"}}' WHERE kind='paper_entry'""",
        f"""UPDATE {execution.INTENTS} SET result=result || '{{"broker_status":"new"}}'
            WHERE result->>'status'='unknown'""",
        f"UPDATE {execution.INTENTS} SET kind='sim_batch'",
        f"DELETE FROM {coord.CLAIMS} WHERE client_order_id IN "
        f"(SELECT client_order_id FROM {execution.INTENTS} WHERE result->>'status'='unknown')",
        f"INSERT INTO {coord.CLAIMS} SELECT 'other',approval_id,gen_random_uuid() FROM {coord.APPROVALS}",
        f"INSERT INTO {execution.PREFLIGHT} VALUES ('{OPEN}',NULL,'{{}}')",
    ):
        with journal.transaction(force_rollback=True):
            journal.execute(damage)
            with pytest.raises(ValueError):
                capture()
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "reconciled"
    assert rc1_supervised.run(journal, client, "verify", OPEN, digest)["status"] == "verified"
    assert capture().tables[execution.INTENTS].rows == 2


def test_lookup_preserves_exact_buy_but_conflicting_balance_blocks_reuse(journal, planning, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 2
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    oid = list(client.accepted)[-1]
    # $400 approved plus the first sale of 7.2 shares at $100.
    journal.execute(f"""UPDATE {execution.INTENTS} SET result=result || '{{"cash_before":"1120.01"}}'
                        WHERE client_order_id=%s""", (oid,))
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "reconciled"
    assert client.lookups == [oid] and len(client.accepted) == 2
    for action in ("verify", "open"):
        with pytest.raises(rc1_approval.PaperReadBlocked, match="RC1_FUNDING_DISCREPANCY"):
            rc1_supervised.run(journal, client, action, OPEN, digest, "planning")
    with pytest.raises(ValueError):
        snapshot_reader(journal, planning, client.account_id)()
    assert client.lookups == [oid] and len(client.accepted) == 2


@pytest.mark.parametrize("sell", [True, False])
def test_terminal_partial_preserves_only_the_confirmed_remainder(journal, planning, monkeypatch, sell):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 1 if sell else 2
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    oid = list(client.accepted)[-1]
    client.accepted[oid].update(status="canceled", filled_qty="1", filled_at=None)
    client.held["A" if sell else "BIL"] = Decimal("15" if sell else "1")
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "partial"
    capture = snapshot_reader(journal, planning, client.account_id)
    assert capture().tables[coord.CLAIMS].rows == client.interrupt
    faults = ([dict(remaining_shares="14"), dict(filled_shares="7.2", remaining_shares="8.8")]
              if sell else [dict(filled_shares="9")])
    for fault in faults:
        with journal.transaction(force_rollback=True):
            journal.execute(f"UPDATE {execution.INTENTS} SET result=result || %s WHERE client_order_id=%s",
                            (Jsonb(fault), oid))
            with pytest.raises(ValueError):
                capture()


def test_quiet_receipt_and_reviewed_cash(journal, planning, monkeypatch):
    assert quiet_review(journal, monkeypatch, OPEN, "200")(CREDIT) == VERIFIED
    capture = snapshot_reader(journal, planning, UUID(int=9))
    assert capture().tables[execution.PREFLIGHT].rows == 1
    for damage in (f"UPDATE {coord.APPROVALS} SET rc1_cash_digest='changed'",
                   f"UPDATE {coord.APPROVALS} SET rc1_review=NULL",
                   f"UPDATE {execution.PREFLIGHT} SET result=result-'paper_account_id'",
                   f"DELETE FROM {execution.PREFLIGHT}"):
        with journal.transaction(force_rollback=True):
            journal.execute(damage)
            with pytest.raises(ValueError):
                capture()


@pytest.mark.parametrize("sell", [True, False])
@pytest.mark.parametrize("reason", ["RC1_MIGRATION_NOT_RELEASED", "PAPER_MARKET_WINDOW_ELAPSED"])
def test_local_refusal_after_claim_requires_review_and_survives_backup(journal, planning, monkeypatch, sell, reason):
    client, digest = setup(monkeypatch, journal)
    prior = int(not sell)

    def guard():
        if journal.execute(f"SELECT count(*) FROM {coord.CLAIMS}").fetchone() == (prior + 1,):
            if reason == "PAPER_MARKET_WINDOW_ELAPSED":
                step.setattr(paper_orders, "past_deadline", lambda _: True)
            else:
                raise PaperReadBlocked(reason)

    with monkeypatch.context() as step, rc1_budget.limited(client):
        guarded = paper_orders.GuardedClient(client, guard)
        result = rc1_supervised.run(journal, guarded, "open", OPEN, digest, "planning")
    assert (result["status"], result["reason"]) == ("blocked", reason)
    assert len(client.accepted) == prior and rc1_approval.pending(journal) == [OPEN]
    capture = snapshot_reader(journal, planning, client.account_id)
    assert capture().tables[coord.CLAIMS].rows == prior
    with pytest.raises(PaperReadBlocked):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    _, resolve = review(monkeypatch, journal, client, digest)
    fields = dict(unsent_id=result["client_order_id"], unattempted=["BIL"] if sell else [])
    assert resolve(**fields) == dict(status="resolved", filled=prior)
    assert capture().tables[execution.INTENTS].rows == prior + 1
    assert not rc1_approval.pending(journal) and len(client.accepted) == prior


def test_only_proven_unsent_may_lack_a_claim(journal, planning, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    with monkeypatch.context() as late:
        late.setattr(paper_sell, "past_deadline", Mock(side_effect=[False, False, True]))
        result = rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    assert result["reason"] == "PAPER_MARKET_WINDOW_ELAPSED"
    capture = snapshot_reader(journal, planning, client.account_id)
    assert capture().tables[coord.CLAIMS].rows == 0
    _, resolve = review(monkeypatch, journal, client, digest)
    assert resolve(unsent_id=result["client_order_id"], unattempted=["BIL"])["status"] == "resolved"
    assert capture().tables[execution.INTENTS].rows == 1
    journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_review=rc1_review-'unattempted'")
    with pytest.raises(ValueError):
        capture()


def test_paper_drill(tmp_path, monkeypatch):
    binaries = Path(os.environ.get("STOCKER_TEST_PG_BIN", "/usr/lib/postgresql/16/bin"))
    if not (binaries / "initdb").exists():
        pytest.skip("Local PostgreSQL 16 binaries unavailable")
    for key in ("PGHOSTADDR", "PGSERVICE", "PGOPTIONS"):
        monkeypatch.delenv(key, raising=False)
    state, files, new = (tmp_path / name for name in ("db", "files", "new"))
    provision.provision(binaries, state)
    shadow = shadow_host.settings(state / "shadow.env")
    dsn = shadow_host.settings(state / "paper.env")["STOCKER_PAPER_DSN"]
    monkeypatch.setattr(rc1_paper_check, "_planning_connection",
                        lambda _: psycopg.connect(shadow["STOCKER_PLANNING_DSN"]))
    with portable._temporary(binaries, state):
        with portable._local(state, "planning", reading=False) as db:
            publication(db, UUID(shadow["STOCKER_RC1_SHADOW_ACCOUNT"]))
        assert "paper_account" not in portable.export(binaries, state, tmp_path / "v1", include_paper=True)
        with psycopg.connect(dsn, autocommit=True) as db:
            client, digest = setup(monkeypatch, db)
            client.interrupt = 2
            with pytest.raises(SystemExit):
                rc1_supervised.run(db, client, "open", OPEN, digest, "planning")
            key, = db.execute(f"SELECT request_id FROM {postgres.TABLE}").fetchone()
            with db.transaction():
                disputes.record(db, OPEN, key, "conflict", {"original": True})
                db.execute(f"SELECT nextval('{portable.SEQUENCE}')")
            assert disputes.review(db, key, "conflict", "confirm-original", "review", paper=True)["status"] == "reviewed"
            for i, lock in enumerate((postgres.ACCOUNT_LOCK, disputes.REVIEW_LOCK)):
                with db.transaction():
                    db.execute("SELECT pg_advisory_xact_lock(%s, %s)", lock)
                    with pytest.raises(ValueError):
                        portable.export(binaries, state, tmp_path / f"busy{i}", include_paper=True)
                    with pytest.raises(portable.SnapshotBusy):
                        portable.fingerprint(state, include_paper=True)
            with pytest.raises(ValueError):
                portable.export(binaries, state, tmp_path / "disabled")
            original = db.execute(f"SELECT * FROM {coord.CLAIMS} ORDER BY 1").fetchall()
            snapshot = portable.export(binaries, state, files, include_paper=True)
            assert portable.fingerprint(state, include_paper=True).model_dump(mode="json") == snapshot
            db.execute(f"SELECT nextval('{portable.SEQUENCE}')")
            assert portable.fingerprint(state, include_paper=True).model_dump(mode="json") != snapshot
    assert snapshot["version"] == "rc1-pg16-v2" and snapshot["paper_account"] == str(client.account_id)
    for change in (dict(version="rc1-pg16-v1"), dict(paper_account=snapshot["account"]), dict(paper_account=None)):
        with pytest.raises(ValueError):
            portable.validate(files, snapshot | change)
    portable.restore(binaries, files, snapshot, new)
    assert not (new / "data/postmaster.pid").exists() and not (new / "market.env").exists()
    settings = shadow_host.settings(new / "paper.env")
    assert set(settings) == {"STOCKER_PAPER_DSN", "STOCKER_PAPER_COORDINATOR_DSN"}
    assert dsn != settings["STOCKER_PAPER_DSN"] == settings["STOCKER_PAPER_COORDINATOR_DSN"]
    with portable._temporary(binaries, new):
        assert portable.export(binaries, new, tmp_path / "again", include_paper=True) == snapshot
        with psycopg.connect(settings["STOCKER_PAPER_DSN"], autocommit=True) as db:
            assert db.execute(f"SELECT * FROM {coord.CLAIMS} ORDER BY 1").fetchall() == original
            # Keep the restored role read-only. Change only an in-memory copy of the receipt.
            with db.transaction(), monkeypatch.context() as damaged, portable._local(new, "planning", reading=True) as plan:
                original_check = portable.rc1_paper_state._outcome

                def oversized(receipt, leg, day, owner):
                    if "notional" in leg:
                        receipt = dict(receipt, broker_status="partially_filled", broker_order_id=str(UUID(int=50)),
                                       filled_shares="1000000", fill_price="100")
                    original_check(receipt, leg, day, owner)

                damaged.setattr(portable.rc1_paper_state, "_outcome", oversized)
                with pytest.raises(ValueError, match="Inconsistent RC1 PAPER history"):
                    portable._journal(db, "paper", paper_account=snapshot["paper_account"], planning=plan)
            assert db.execute(f"SELECT last_value,is_called FROM {portable.SEQUENCE}").fetchone() == (2, True)
            assert db.execute(f"SELECT decision,evidence FROM {disputes.DISPUTES}").fetchone() == (
                "confirm-original", "review")
            assert rc1_approval.pending(db) == [OPEN]
            assert execution.outstanding_order_id(db, "") == list(client.accepted)[-1]
            assert db.execute("SHOW transaction_read_only").fetchone() == ("on",)
            db.execute("SET default_transaction_read_only=off")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(f"DELETE FROM {coord.CLAIMS}")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(f"INSERT INTO {execution.INTENTS} DEFAULT VALUES")
