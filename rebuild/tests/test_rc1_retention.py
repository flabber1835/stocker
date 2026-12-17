"""Local retention must preserve unfinished orders and unpaid claims across retries."""

from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from deploy import rc1_backup as local, rc1_database as portable, rc1_files as files, rc1_retention
from stocker_batch import execution, simulator
from test_rc1_backup import FIRST, REV, meta
from test_rc1_database import build, replace_disputes, seed
from test_rc1_restart import counts, recover, sealed as sealed


def test_rotation_preserves_disputes_rejections_and_sequence(disposable_database, tmp_path):
    with psycopg.connect(disposable_database) as db:
        build(db, "planning")
        seed(db, str(UUID(int=1)))
        db.execute("INSERT INTO stocker_rebuild.alpaca_rejected_captures VALUES ('bad','plan','{}')")

        def candidate(label, *, damage=None):
            folder = tmp_path / label
            folder.mkdir(mode=0o700)
            manifest = meta(folder, FIRST)
            for path in (folder / "database").glob("planning.*"):
                path.unlink()
            manifest.database.journals["planning"] = portable._journal(db, "planning", folder / "database")
            if damage:
                db.execute(damage)
                replace_disputes(db, folder / "database", manifest.database.journals["planning"])
            digest = files.seal(folder, manifest)
            return folder, files.verify(folder, REV, digest)

        work, original = candidate("first")
        digest = original.result()["sha256"]
        prior = tmp_path / f"{FIRST}-{digest}"
        work.rename(prior)
        for label, change in (
            ("deleted", "DELETE FROM stocker_rebuild.plan_disputes"),
            ("conflict", "UPDATE stocker_rebuild.plan_disputes SET conflict_request_id='new'"),
            ("blank", """UPDATE stocker_rebuild.plan_disputes
                        SET reviewed_at=now(), decision='retire', evidence=chr(160)"""),
            ("partial", "UPDATE stocker_rebuild.plan_disputes SET reviewed_at=now()"),
            ("incoming", """UPDATE stocker_rebuild.plan_disputes SET incoming='{"other":1}'"""),
            ("close", "UPDATE stocker_rebuild.close_runs SET result='{}'"),
            ("lost", "DELETE FROM stocker_rebuild.alpaca_rejected_captures"),
            ("reused", "SELECT setval('stocker_rebuild.plan_disputes_sequence_seq',2,false)"),
            ("rollback", "SELECT setval('stocker_rebuild.plan_disputes_sequence_seq',1,true)"),
        ):
            with db.transaction(force_rollback=True):
                if label in ("blank", "partial"):
                    staged, current = candidate(label, damage=change)
                else:
                    db.execute(change)
                    staged, current = candidate(label)
                with pytest.raises(ValueError):
                    local._prune(tmp_path, current, staged=staged)
                assert files.verify(prior, REV, digest) == original
            db.execute("SELECT setval('stocker_rebuild.plan_disputes_sequence_seq',2,true)")

        db.execute("""UPDATE stocker_rebuild.plan_disputes
                      SET reviewed_at=now(), decision='retire', evidence='reviewed'""")
        staged, reviewed = candidate("reviewed")
        local._prune(tmp_path, reviewed, staged=staged)
        assert not prior.exists()
        retained = tmp_path / f"{FIRST}-{reviewed.result()['sha256']}"
        db.execute("UPDATE stocker_rebuild.plan_disputes SET evidence='changed'")
        staged, changed = candidate("changed")
        with pytest.raises(ValueError):
            local._prune(tmp_path, changed, staged=staged)
        assert files.verify(retained, REV, reviewed.result()["sha256"]) == reviewed


def test_pending_and_settled_rows_survive_larger_exports(disposable_database, tmp_path):
    with psycopg.connect(disposable_database) as db:
        build(db, "planning")
        seed(db, str(UUID(int=1)))
        db.execute("INSERT INTO stocker_sim.claims VALUES (%s,'stock',12,'2026-12-18',NULL,true)", (UUID(int=2),))

        def export(name):
            folder = tmp_path / name
            folder.mkdir()
            journal = portable._journal(db, "planning", folder)
            return folder, SimpleNamespace(journals={"planning": journal}, paper_account=None)

        pending = export("pending")
        db.execute("""INSERT INTO stocker_rebuild.open_intents
                      (client_order_id,plan_request_id,kind,security_id,shares,result)
                      VALUES ('earlier','plan','sim_batch','second',1,'{"status":"unknown"}')""")
        db.execute("INSERT INTO stocker_sim.claims VALUES (%s,'stock',10,'2026-12-18',NULL,true)", (UUID(int=1),))
        db.execute("UPDATE stocker_sim.claims SET activity_id='paid' WHERE action_id=%s", (UUID(int=2),))
        db.execute("""UPDATE stocker_rebuild.open_intents SET result='{"status":"reconciled"}'
                      WHERE client_order_id='order'""")
        complete = export("complete")
        rc1_retention.verify_history(*pending, *complete)
        for label, sql in (
            ("lost-credit", "DELETE FROM stocker_sim.claims WHERE activity_id='paid'"),
            ("lost-intent", "DELETE FROM stocker_rebuild.open_intents WHERE client_order_id='order'"),
            ("claim-edit", "UPDATE stocker_sim.claims SET amount=13 WHERE activity_id='paid'"),
            ("order-edit", "UPDATE stocker_rebuild.open_intents SET shares=2 WHERE client_order_id='order'"),
        ):
            with db.transaction(force_rollback=True):
                db.execute(sql)
                bad = export(label)
                with pytest.raises(ValueError):
                    rc1_retention.verify_history(*pending, *bad)
        with db.transaction(force_rollback=True):
            db.execute("UPDATE stocker_sim.claims SET activity_id=NULL")
            with pytest.raises(ValueError):
                rc1_retention.verify_history(*complete, *export("unpaid"))
        db.execute("""UPDATE stocker_rebuild.open_intents SET result='{"status":"unknown"}'""")
        with pytest.raises(ValueError):
            rc1_retention.verify_history(*complete, *export("undone"))


def test_rejected_order_requires_matching_evidence(sealed, monkeypatch):
    r = sealed

    def reject(db, oid, sid, amount, *args):
        assert simulator.claim_order(db, oid)
        simulator.record_rejection(db, oid, sid, "TEST_REJECTION", notional=amount)

    monkeypatch.setattr(execution, "buy_by_notional", reject)
    assert recover(r, True)["reason"] == "RC1_OPENING_UNRESOLVED"
    assert counts(r) == (1, 1, 0) and recover(r)["status"] == "ready"
    r.db.execute("UPDATE stocker_sim.rejections SET notional=notional+1")
    assert recover(r)["status"] == "blocked"


def test_space_is_checked_during_copy(disposable_database, tmp_path):
    with psycopg.connect(disposable_database) as db:
        build(db, "planning")
        seed(db, str(UUID(int=1)))
        check = Mock(side_effect=OSError("space"))
        with pytest.raises(OSError, match="space"):
            portable._journal(db, "planning", tmp_path, check_space=check)
        check.assert_called_once()
        assert all(path.stat().st_size == 0 for path in tmp_path.iterdir())
