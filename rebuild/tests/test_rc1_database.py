"""Falsifiers for local RC1 database portability. No network broker or host credentials."""

from copy import deepcopy
from datetime import date
import os
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest

from deploy import provision, rc1_database as portable, shadow_host
from stocker_batch import disputes, execution, figi_cache, paper_coordination, postgres, rc1_collect
from stocker_batch import sentinel_checkpoints, simulator


def build(db, name):
    postgres.initialize(db)
    execution.initialize(db)
    if name == "planning":
        simulator.initialize(db)
        sentinel_checkpoints.initialize(db)
        figi_cache.initialize(db)
        rc1_collect.initialize(db)
    else:
        paper_coordination.initialize(db)


def seed(db, account):
    db.execute("""INSERT INTO stocker_rebuild.close_runs
                  VALUES ('plan', '2026-12-17', '{}', '{"status":"projected"}')""")
    db.execute("""INSERT INTO stocker_rebuild.open_intents
                  (client_order_id,plan_request_id,kind,security_id,shares,result)
                  VALUES ('order','plan','sim_batch','test',1,'{"status":"unknown"}')""")
    db.execute("""INSERT INTO stocker_rebuild.open_preflight
                  VALUES ('2026-12-17',NULL,'{}'),('2026-12-17','plan','{}')""")
    db.execute("""INSERT INTO stocker_rebuild.plan_disputes
                  (target_session,plan_request_id,conflict_request_id,incoming)
                  VALUES ('2026-12-17','plan','other','{}')""")
    # A skipped sequence number must survive even though it is above max(sequence).
    db.execute("SELECT nextval('stocker_rebuild.plan_disputes_sequence_seq')")
    db.execute("INSERT INTO stocker_rebuild.rc1_publication VALUES ('2026-12-16',%s,%s,100,'plan','digest')",
               (b"\x00\xff", UUID(account)))
    db.execute("INSERT INTO stocker_sim.cash(balance) VALUES (100.123456789)")


def replace_disputes(db, folder, journal):
    """Emulate a checksummed stream from an older exporter without qualifying its rows."""
    key = disputes.DISPUTES
    with (folder / f"planning.{key}.bin").open("wb") as stream:
        journal.tables[key] = portable._table(db, key, portable.TABLES["planning"][key], stream)


def test_first_export_requires_reproducible_dispute_sequence(disposable_database):
    with psycopg.connect(disposable_database) as db:
        build(db, "planning")
        seed(db, str(uuid4()))
        for option in ("INCREMENT BY 2", "CACHE 2", "CYCLE", "MAXVALUE 100"):
            with db.transaction(force_rollback=True):
                db.execute(f"ALTER SEQUENCE {portable.SEQUENCE} {option}")
                with pytest.raises(ValueError):
                    portable._journal(db, "planning")
        maximum = 2**63 - 1
        db.execute(f"SELECT setval('{portable.SEQUENCE}', %s, false)", (maximum,))
        assert portable._journal(db, "planning").last_value == maximum
        assert db.execute(f"SELECT nextval('{portable.SEQUENCE}')").fetchone() == (maximum,)
        with pytest.raises(ValueError):
            portable._journal(db, "planning")


def test_first_export_checks_every_dispute(disposable_database, tmp_path):
    with psycopg.connect(disposable_database) as db:
        build(db, "planning")
        seed(db, str(uuid4()))
        # A later valid, reviewed report must not hide damage to an older pending one.
        disputes.record(db, date(2026, 12, 17), "plan", "later", {"legacy": {"reason": "SESSION_ALREADY_PLANNED"}})
        db.commit()
        assert disputes.review(db, "plan", "later", "retire", "source", paper=False)["status"] == "reviewed"
        for change in (
            "reviewed_at=now()",
            "decision='confirm-original', evidence='source'",
            "reviewed_at=now(), decision='retire', evidence=chr(160)",
            "reviewed_at='infinity', decision='retire', evidence='source'",
            "recorded_at='-infinity'",
            "conflict_request_id=plan_request_id",
            "conflict_request_id=chr(160)",
            "plan_request_id='unknown'",
            "target_session='2026-12-18'",
            "incoming='null'",
        ):
            with db.transaction(force_rollback=True):
                db.execute(f"UPDATE stocker_rebuild.plan_disputes SET {change} WHERE sequence=1")
                with pytest.raises(ValueError):
                    portable._journal(db, "planning", tmp_path)
        with db.transaction(force_rollback=True):
            db.execute("""INSERT INTO stocker_rebuild.plan_disputes
                          (sequence,target_session,plan_request_id,conflict_request_id,incoming)
                          OVERRIDING SYSTEM VALUE VALUES (0,'2026-12-17','plan','bad','{}')""")
            with pytest.raises(ValueError):
                portable._journal(db, "planning", tmp_path)
        assert not list(tmp_path.iterdir())
        pending = portable._journal(db, "planning")
        assert pending.last_value == 3 and pending.tables[disputes.DISPUTES].rows == 2
        db.commit()
        assert disputes.review(db, "plan", "other", "confirm-original", "ref", paper=False)["status"] == "reviewed"
        assert portable._journal(db, "planning", tmp_path).last_value == 3


def test_restore_checks_disputes_without_a_prior_generation(disposable_database, tmp_path):
    account = str(uuid4())
    with psycopg.connect(disposable_database) as db:
        build(db, "planning")
        with db.transaction(force_rollback=True):
            seed(db, account)
            journal = portable._journal(db, "planning", tmp_path)
            db.execute("""UPDATE stocker_rebuild.plan_disputes
                          SET decision='confirm-original', evidence='missing review time'""")
            replace_disputes(db, tmp_path, journal)
        snapshot = portable.Snapshot(version="rc1-pg16-v1", account=account, session="2026-12-16",
                                     journals={"planning": journal})
        with pytest.raises(ValueError):
            portable._load(db, tmp_path, "planning", snapshot)


def test_journals(disposable_databases, tmp_path):
    prior = str(uuid4())
    result = {}
    for name in portable.TABLES:
        with psycopg.connect(disposable_databases()) as db:
            build(db, name)
            if name == "planning":
                seed(db, prior)
                assert portable._identity(db, prior) == date(2026, 12, 16).isoformat()
                with pytest.raises(ValueError):
                    portable._identity(db, str(uuid4()))
            portable._schema(db, name)
            result[name] = portable._journal(db, name, tmp_path)
            db.execute("ALTER TABLE stocker_rebuild.close_runs ADD COLUMN unexpected text")
            with pytest.raises(ValueError):
                portable._schema(db, name)

    snap = portable.Snapshot(version="rc1-pg16-v1", account=prior, session="2026-12-16", journals=result)
    meta = snap.model_dump(mode="json")
    portable.validate(tmp_path, meta)
    for name in portable.TABLES:
        with psycopg.connect(disposable_databases()) as db:
            build(db, name)
            portable._load(db, tmp_path, name, snap)
            if name == "planning":
                assert db.execute("SELECT balance::text FROM stocker_sim.cash").fetchone() == ("100.123456789",)
                status = db.execute("SELECT result->>'status' FROM stocker_rebuild.open_intents").fetchone()
                assert status == ("unknown",)
                assert db.execute("SELECT nextval('stocker_rebuild.plan_disputes_sequence_seq')").fetchone() == (3,)
                with pytest.raises(ValueError):
                    portable._load(db, tmp_path, name, snap)
            else:
                db.execute("INSERT INTO stocker_rebuild.paper_account(account_id) VALUES (%s)", (uuid4(),))
                refused = tmp_path / "refused"
                refused.mkdir()
                with pytest.raises(ValueError):
                    portable._journal(db, name, refused)
                assert not list(refused.iterdir())
                refused.rmdir()

    bad = deepcopy(meta)
    bad["journals"]["planning"]["tables"].pop("stocker_sim.fills")
    with pytest.raises(ValueError):
        portable.validate(tmp_path, bad)
    bad = deepcopy(meta)
    bad["journals"]["paper"]["tables"]["stocker_rebuild.paper_submission_claims"]["rows"] = 1
    with pytest.raises(ValueError):
        portable.validate(tmp_path, bad)
    bad = dict(meta, account="invalid\nSETTING='bad'")
    with pytest.raises(ValueError):
        portable.validate(tmp_path, bad)

    path = tmp_path / "planning.stocker_rebuild.open_intents.bin"
    alias = tmp_path / "alias"
    alias.hardlink_to(path)
    with pytest.raises(ValueError):
        with portable._binary(path):
            pytest.fail("accepted a linked table")
    alias.unlink()
    path.write_bytes(path.read_bytes()[:-1])
    with pytest.raises(ValueError):
        portable.validate(tmp_path, meta)


def test_drill(tmp_path, monkeypatch):
    binaries = Path(os.environ.get("STOCKER_TEST_PG_BIN", "/usr/lib/postgresql/16/bin"))
    if not (binaries / "initdb").exists():
        pytest.skip("Local PostgreSQL 16 binaries unavailable")
    for key in ("PGHOSTADDR", "PGSERVICE", "PGOPTIONS"):
        monkeypatch.delenv(key, raising=False)
    state, files, new = (tmp_path / name for name in ("db", "files", "new"))
    provision.provision(binaries, state)
    account = shadow_host.settings(state / "shadow.env")["STOCKER_RC1_SHADOW_ACCOUNT"]
    with portable._temporary(binaries, state):
        with portable._local(state, "planning", reading=False) as db:
            seed(db, account)
        with portable._local(state, "paper", reading=False) as db:
            assert paper_coordination.dedicated(db)
            db.execute("ALTER TABLE stocker_rebuild.paper_plan_approvals "
                       "DROP COLUMN rc1_verified_at, DROP COLUMN rc1_review, DROP COLUMN rc1_cash_digest")
            assert paper_coordination.dedicated(db)
        snapshot = portable.export(binaries, state, files)
        assert snapshot["account"] == account
        assert snapshot["session"] == "2026-12-16"
        with portable._local(state, "planning", reading=False) as db:
            db.execute("INSERT INTO stocker_rebuild.paper_account(account_id) VALUES (%s)", (uuid4(),))
        with pytest.raises(ValueError):
            portable.export(binaries, state, tmp_path / "bound")
    with pytest.raises(ValueError):
        portable.restore(binaries, files, snapshot, state)

    def finalize():
        assert not (new / "initialized").exists()
        assert not (new / "data/postmaster.pid").exists()
        (new / "captures/example").write_bytes(b"retained")

    portable.restore(binaries, files, snapshot, new, finalize=finalize)
    assert (new / "captures/example").read_bytes() == b"retained"
    assert (new / "initialized").exists()
    assert not (new / "data/postmaster.pid").exists()
    assert not (new / "market.env").exists()
    settings = shadow_host.settings(new / "shadow.env")
    assert settings["STOCKER_RC1_SHADOW_ACCOUNT"] == account
    assert settings["STOCKER_RC1_DIRECTORY"] == str(new / "captures")
    with portable._temporary(binaries, new):
        assert portable.export(binaries, new, tmp_path / "again") == snapshot

    wrong = dict(snapshot, account=str(uuid4()))
    failed = tmp_path / "bad"
    with pytest.raises(ValueError):
        portable.restore(binaries, files, wrong, failed)
    assert not (failed / "initialized").exists()
    assert not (failed / "data/postmaster.pid").exists()
