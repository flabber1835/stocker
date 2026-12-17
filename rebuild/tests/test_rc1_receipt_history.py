"""Published shadow sessions still require their own sealed daily evidence."""

from datetime import timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from uuid import UUID

import pytest

from deploy import provision, rc1_backup as local, rc1_database as database, rc1_files as files, recovery, shadow_host
from stocker_batch import rc1_restart
from stocker_batch import rc1_daily as daily, rc1_repair as repair
from stocker_batch.planning import PlanningRefused
from test_rc1_backup import REV, meta
from test_rc1_repair import run
from test_rc1_restart import counts, recover, sealed as sealed, sealed_history


@pytest.fixture
def published(sealed, monkeypatch):
    r = sealed
    assert recover(r, True)["replayed"] == 4
    clock = Mock()
    clock.now.return_value = r.now()
    monkeypatch.setattr(daily, "datetime", clock)
    return r


def pending(r):
    env = dict(STOCKER_PLANNING_DSN=r.dsn, STOCKER_RC1_DIRECTORY=str(r.root),
               STOCKER_RC1_SHADOW_ACCOUNT=str(r.account))
    return recovery.pending(env, r.day, r.now() + timedelta(hours=1))


def test_missing_earlier_receipt_wakes_repair_and_reuses_local_pin(published, monkeypatch):
    r = published
    day = r.days[0]
    path = daily.receipt_path(r.root, day)
    original = daily.Receipt.model_validate_json(path.read_bytes())
    path.unlink()
    assert pending(r)
    for apply in False, True:
        check = recover(r, apply)
        assert check["status"] == "blocked" and check["session"] == str(day)
        assert check["replayed"] == 0 and not path.exists()
    result = run(r, monkeypatch)
    assert result["status"] == "complete" and result["recovered"] == [str(day)]
    assert daily.Receipt.model_validate_json(path.read_bytes()) == original.model_copy(
        update=dict(version="rc1-daily-recovered-1", captured_at=r.now()))
    assert not pending(r)
    assert run(r, monkeypatch)["recovered"] == []
    assert recover(r, True)["replayed"] == 0 and counts(r) == (5, 4, 20)


@pytest.mark.parametrize("damage", ["missing_pin", "wrong_pin", "prior_plan", "receipt", "missing_batches"])
def test_published_receipt_conflict_preserves_original_evidence(published, monkeypatch, damage):
    r = published
    day = r.days[0]
    path = daily.receipt_path(r.root, day)
    if damage == "receipt":
        path.write_bytes(b"corrupt")
    elif damage == "wrong_pin":
        r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET input_digest=%s WHERE session=%s", (bytes(32), day))
    else:
        path.unlink()
        if damage == "missing_pin":
            r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET input_digest=NULL WHERE session=%s", (day,))
        elif damage == "prior_plan":
            r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET plan_digest='other' WHERE session=%s", (day,))
        else:
            for batch in r.root.glob("*.gz"):
                batch.unlink()
    before = {p: p.read_bytes() for p in r.root.rglob("*") if p.is_file()}
    if path.exists() or damage == "missing_batches":
        with pytest.raises(PlanningRefused):
            pending(r)
    else:
        assert pending(r)
    assert recover(r)["status"] == "blocked"
    result = run(r, monkeypatch)
    assert result["status"] == "blocked" and result["session"] == str(day)
    assert result["recovered"] == [] and counts(r) == (5, 4, 20)
    assert before == {p: p.read_bytes() for p in r.root.rglob("*") if p.is_file()}


def test_published_backlog_preserves_today_and_bounded_attempts(published, monkeypatch):
    r = published
    for day in r.days:
        daily.receipt_path(r.root, day).unlink()
    monkeypatch.setattr(repair, "MAX_OLDER", 2)
    first = run(r, monkeypatch)
    assert first["reason"] == "RC1_REPAIR_PENDING"
    assert first["recovered"] == list(map(str, [r.day, *r.days[:2]]))
    assert pending(r)
    assert run(r, monkeypatch)["recovered"] == [str(r.days[2])]
    assert not pending(r) and counts(r) == (5, 4, 20)


def test_exact_receipt_repair_preserves_next_backup(monkeypatch):
    pg = Path(os.environ.get("STOCKER_TEST_PG_BIN", "/usr/lib/postgresql/16/bin"))
    if not (pg / "initdb").exists():
        pytest.skip("Local PostgreSQL 16 binaries unavailable")
    for name in ("PGHOSTADDR", "PGSERVICE", "PGOPTIONS"):
        monkeypatch.delenv(name, raising=False)
    with TemporaryDirectory() as private:
        state = Path(private) / "state"
        provision.provision(pg, state)
        path = state / "shadow.env"
        env = shadow_host.settings(path)
        path.write_text(path.read_text().replace(env["STOCKER_RC1_SHADOW_ACCOUNT"], str(UUID(int=891))))
        with database._temporary(pg, state), sealed_history(
                env["STOCKER_PLANNING_DSN"], state / "captures", monkeypatch) as r:
            clock = Mock()
            clock.now.return_value = r.now()
            monkeypatch.setattr(rc1_restart, "datetime", clock)
            assert recover(r, True)["replayed"] == 4
            day = r.days[0]
            receipt = daily.receipt_path(r.root, day)
            original = receipt.read_bytes()
            backup = local.backup(pg, state, REV, r.day)
            receipt.unlink()
            with local._exclusive(state):
                assert run(r, monkeypatch)["reason"] == "RC1_REPAIR_BACKUP_INVALID"
            assert not receipt.exists()
            change = "UPDATE stocker_rebuild.rc1_rehearsal SET input_digest=%s WHERE session=%s"
            r.db.execute(change, (bytes(32), day))
            assert run(r, monkeypatch)["status"] == "blocked" and not receipt.exists()
            r.db.execute(change, (bytes.fromhex(daily.Receipt.model_validate_json(original).input_sha256), day))
            assert run(r, monkeypatch)["recovered"] == [str(day)]
            assert receipt.read_bytes() == original and counts(r) == (5, 4, 20)
            assert local.backup(pg, state, REV, r.day) == backup
            receipt.unlink()
            saved = state / "backups" / f"{r.day}-{backup['sha256']}"
            (saved / receipt.relative_to(state)).write_bytes(b"damaged")
            assert run(r, monkeypatch)["reason"] == "RC1_REPAIR_BACKUP_INVALID"
            assert not receipt.exists() and saved.is_dir()


def test_conflicting_retained_copies_are_not_a_recovery_source(published):
    r = published
    state = r.root / "private"
    folder = state / "backups"
    state.mkdir(mode=0o700)
    folder.mkdir(mode=0o700)
    day = r.days[0]
    saved = daily.Receipt.model_validate_json(daily.receipt_path(r.root, day).read_bytes())
    for seconds in (0, 1):
        work = folder / "work"
        work.mkdir(mode=0o700)
        manifest = meta(work, r.day)
        path = daily.receipt_path(work / "captures", day)
        path.write_bytes(saved.model_copy(update=dict(captured_at=saved.captured_at + timedelta(seconds=seconds))).encode())
        path.chmod(0o600)
        manifest.captures.update(files.captures(work / "captures", sealed=True))
        work.rename(folder / f"{r.day}-{files.seal(work, manifest)}")
        if not seconds:
            assert local.retained_receipts(state, UUID(int=1), r.day, r.day, [day]) == {day: saved.encode()}
    with pytest.raises(ValueError):
        local.retained_receipts(state, UUID(int=1), r.day, r.day, [day])
