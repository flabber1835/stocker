"""A retrospective Friday formation has no same-day collection to recover."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from deploy import backup_status, provision, rc1_backup, rc1_database, recovery, shadow_host
from stocker_batch import rc1_handover, rc1_repair, rc1_restart
from stocker_batch.planning import closing_calendar
from test_rc1_backup import REV
from test_rc1_cold_start import cold, environment, offline
import test_rc1_formation as fixture


def test_weekend_formation_drill_does_not_claim_daily_capture(environment, monkeypatch):
    pg = Path(os.environ.get("STOCKER_TEST_PG_BIN", "/usr/lib/postgresql/16/bin"))
    if not (pg / "initdb").exists():
        pytest.skip("Local PostgreSQL 16 binaries unavailable")
    day = date(2026, 12, 11)
    weekend = datetime.fromisoformat("2026-12-12T23:01:00Z")
    calendar = closing_calendar(day)
    following = calendar.next_session(day).date()
    clock = Mock(wraps=datetime)
    clock.now.return_value = weekend
    monkeypatch.setattr(rc1_restart, "datetime", clock)
    monkeypatch.setattr(fixture, "DAYS", tuple(calendar.sessions_window(day, -426).date))
    root, *_, reader = environment
    reader.return_value = replace(fixture.panel(), bill=Decimal("91.53"))
    monkeypatch.setattr(cold.inputs, "now", lambda: weekend - timedelta(days=1))
    expected = cold.run(root, day, fixture.CASH)["sha256"]
    monkeypatch.setattr(cold.inputs, "now", lambda: weekend)
    offline(monkeypatch)
    with TemporaryDirectory() as private:
        state = Path(private) / "state"
        provision.provision(pg, state)
        env = shadow_host.settings(state / "shadow.env")
        owner = env["STOCKER_RC1_SHADOW_ACCOUNT"]
        monkeypatch.setattr(shadow_host, "inspect", lambda *_: (env, "pin"))
        # CI installs PostgreSQL outside the release layout. Exercise the same
        # command and real binaries on both bundled and system installations.
        release = state.parent / "release"
        runtime = release / "runtime/pg16"
        runtime.mkdir(parents=True)
        (runtime / "bin").symlink_to(pg.resolve(), target_is_directory=True)
        monkeypatch.setattr(recovery, "RELEASE", release)
        args = SimpleNamespace(command="backup", state=state, revision=REV, pin="pin", scheduled=True)
        with rc1_database._temporary(pg, state), psycopg.connect(env["STOCKER_PLANNING_DSN"], autocommit=True) as db:
            rc1_handover.publish(db, root, day, fixture.CASH, UUID(owner), expected)
            assert not recovery.pending(env, day, weekend)
            assert rc1_repair.repair(env, clock=lambda: weekend)["status"] == "complete"
            report = recovery.command(args, weekend)
            assert report["status"] == "verified" and report["formation_seed"] and not report["captured"]
            assert backup_status.current(state, REV, owner, day, bounded=True)
            assert not backup_status.current(state, REV, owner, following)
            assert recovery.pending(env, following, weekend + timedelta(days=2))
            source = state / "backups" / f"{day}-{report['sha256']}"
            restored = rc1_backup.restore(pg, source, REV, report["sha256"], state.parent / "copy")
            assert restored["status"] == "restored-stopped" and restored["formation_seed"]
            assert not (state.parent / "copy/captures/daily" / f"{day}.json").exists()
            clock.now.return_value = weekend + timedelta(days=2)
            missed = recovery.command(args, clock.now.return_value)
            assert missed["status"] == "attention" and missed["reason"] == "RC1_DAILY_INCOMPLETE"
            assert "formation_seed" not in missed and not backup_status.current(state, REV, owner, following)
            db.execute("UPDATE stocker_rebuild.rc1_panel SET evidence='unexpected' WHERE session=%s", (day,))
            assert recovery.pending(env, day, weekend)
