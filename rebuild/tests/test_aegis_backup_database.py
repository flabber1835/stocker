"""A real, disconnected PG16 pair with a pending approval and unresolved PAPER intent."""

from contextlib import contextmanager
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import UUID

import psycopg
import pytest

from aegis_backup import database as pg
from stocker_batch import disputes, execution, paper_coordination, postgres, testudo_evidence


ACCOUNT = UUID(int=77)
TOOLS = Path(os.environ.get("STOCKER_TEST_PG_BIN", "/usr/lib/postgresql/16/bin"))


@contextmanager
def _sample(tmp, monkeypatch):
    if not (TOOLS / "initdb").exists():
        pytest.skip("Local PostgreSQL 16 binaries unavailable")
    with pg._cluster(tmp, TOOLS) as (socket, user):
        monkeypatch.setattr(pg, "SOCKET", socket)
        monkeypatch.setattr(pg, "USERS", dict.fromkeys(pg.DATABASES, user))
        monkeypatch.setattr(pg.aegis_daily, "DSN", f"postgresql://rc1_shadow@/testudo_shadow?host={socket}")
        settings = SimpleNamespace(paper=ACCOUNT), {}, f"postgresql://rc1_paper@/paper?host={socket}"
        with pg._connect(socket, "testudo_shadow", user, readonly=False) as shadow:
            testudo_evidence.initialize(shadow)
            shadow.execute("INSERT INTO testudo_evidence.days VALUES ('2026-12-29','pin','digest', %s)",
                           (bytes(range(256)),))
        with pg._connect(socket, "paper", user, readonly=False) as db:
            for module in (postgres, execution, paper_coordination):
                module.initialize(db)
            db.execute("INSERT INTO stocker_rebuild.paper_account(account_id) VALUES (%s)", (ACCOUNT,))
            db.execute("""INSERT INTO stocker_rebuild.close_runs VALUES ('p','2026-12-29','{}','{}');
                INSERT INTO stocker_rebuild.alpaca_rejected_captures VALUES ('rejected','p','{}');
                INSERT INTO stocker_rebuild.open_intents
                    (client_order_id,plan_request_id,security_id,notional,kind,result)
                    VALUES ('order','p','T0',101.25,'paper_entry','{"status":"unknown"}');
                INSERT INTO stocker_rebuild.open_preflight VALUES ('2026-12-29','p','{}');
                INSERT INTO stocker_rebuild.plan_disputes
                    (target_session,plan_request_id,conflict_request_id,incoming)
                    VALUES ('2026-12-29','p','r','{}')""")
            db.execute("""INSERT INTO stocker_rebuild.paper_plan_approvals
                       (approval_id,plan_request_id,account_id,target_session,nonce)
                       VALUES ('key','p',%s,'2026-12-29',%s)""", (ACCOUNT, UUID(int=10)))
            db.execute("INSERT INTO stocker_rebuild.paper_submission_claims VALUES ('order','key',%s)", (UUID(int=5),))
            yield settings, db


def test_detached_round_trip(monkeypatch):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = root / "backup"
        with _sample(root, monkeypatch) as (settings, original):
            # Simulate a separate process committing after the row proof but
            # before pg_dump connects. Only the exported snapshot still agrees.
            run = pg._run

            def changed(binary, *args, **kwargs):
                if binary.name == "pg_dump" and "stocker_rebuild" in args:
                    original.execute("UPDATE stocker_rebuild.open_intents SET result='{}'")
                return run(binary, *args, **kwargs)

            monkeypatch.setattr(pg, "_run", changed)
            meta = pg.capture(folder, settings, TOOLS)
            assert meta["paper"]["sequence"] == {"last_value": 1, "is_called": True}
            assert all(t["rows"] == 1 for t in meta["paper"]["tables"].values())
            assert {p.name for p in folder.iterdir()} == {"paper.dump", "shadow.dump", "database.json"}
            assert all(p.stat().st_mode & 0o777 == 0o600 for p in folder.iterdir())
            with pg.restored(folder, TOOLS, scratch=root) as (shadow, paper):
                socket = Path(paper.info.host)
                assert shadow.info.host == paper.info.host != original.info.host
                assert paper.execute("SELECT result FROM stocker_rebuild.open_intents").fetchall() == [
                    ({"status": "unknown"},)]
                approvals = paper.execute("SELECT rc1_verified_at FROM stocker_rebuild.paper_plan_approvals")
                assert approvals.fetchall() == [(None,)]
                payload = shadow.execute("SELECT observation FROM testudo_evidence.days")
                assert payload.fetchall() == [(bytes(range(256)),)]
                for db, table in ((paper, "stocker_rebuild.open_intents"), (shadow, "testudo_evidence.days")):
                    assert db.autocommit and db.read_only is True
                    assert db.execute("SHOW transaction_read_only").fetchone() == ("on",)
                    assert db.execute("SHOW listen_addresses").fetchone() == ("",)
                    assert db.execute("SELECT has_table_privilege(%s,'UPDATE')", (table,)).fetchone() == (False,)
                    with pytest.raises(psycopg.Error):
                        db.execute(f"DELETE FROM {table}")
            assert not socket.exists() and paper.closed and shadow.closed
            assert original.execute("SELECT result FROM stocker_rebuild.open_intents").fetchall() == [({},)]


def test_source_busy_or_wrong_binding(monkeypatch):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        with _sample(root, monkeypatch) as (settings, original):
            for n, key in enumerate((postgres.ACCOUNT_LOCK, disputes.LOCAL_REPORT_LOCK, disputes.REVIEW_LOCK)):
                with original.transaction():
                    original.execute("SELECT pg_advisory_xact_lock(%s,%s)", key)
                    with pytest.raises(ValueError):
                        pg.capture(root / str(n), settings, TOOLS)
                    assert not list((root / str(n)).iterdir())
            settings[0].paper = UUID(int=99)
            with pytest.raises(ValueError):
                pg.capture(root / "unbound", settings, TOOLS)


def test_recomputed_rows_and_exact_bytes_are_required(monkeypatch):
    with TemporaryDirectory() as tmp:
        root, folder = Path(tmp), Path(tmp) / "db"
        with _sample(root, monkeypatch) as (settings, _):
            meta = pg.capture(folder, settings, TOOLS)
        proof = meta["paper"]["tables"]["stocker_rebuild.open_intents"]
        proof["sha256"] = "0" * 64
        (folder / "database.json").write_text(json.dumps(meta))
        with pytest.raises(ValueError):
            with pg.restored(folder, TOOLS, scratch=root):
                pytest.fail("accepted a different execution fingerprint")
        assert list(root.iterdir()) == [folder]
        (folder / "paper.dump").write_bytes(b"broken")
        monkeypatch.setattr(pg, "_cluster", lambda *_: pytest.fail("started before archive verification"))
        with pytest.raises(ValueError):
            with pg.restored(folder, TOOLS):
                pytest.fail("accepted changed dump")


@pytest.mark.parametrize("payload", [b"CREATE FUNCTION evil();\n", b"ALTER TABLE x DROP COLUMN y;\n",
                                     b"COPY other.table (id) FROM stdin;\n", b"SELECT 1;\n"])
def test_archived_statements_are_never_executed(payload):
    with pytest.raises(ValueError):
        pg._load(None, "shadow", BytesIO(payload), {})


def test_no_remote_or_alternate_source(tmp_path):
    with pytest.raises(ValueError):
        pg.capture(tmp_path / "unused", (None, {}, "postgresql://other/another"), TOOLS)
    assert not list(tmp_path.iterdir())
