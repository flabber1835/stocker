"""Published shadow sessions still require their own sealed daily evidence."""

from contextlib import ExitStack
from dataclasses import replace
from datetime import timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from deploy import provision, rc1_backup as local, rc1_database as database, rc1_files as files, recovery, shadow_host
from stocker_batch import execution, rc1_restart
from stocker_batch import rc1_daily as daily, rc1_repair as repair, rc1_schedule as schedule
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


@pytest.mark.parametrize("prepared", [True, False])
def test_scheduled_retry_with_live_receipt_requires_intact_opening_link(published, prepared):
    r = published
    if prepared:
        r.db.execute("DELETE FROM stocker_rebuild.rc1_publication WHERE session=%s", (r.day,))
    r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET plan_digest='wrong' WHERE session=%s", (r.day,))
    result = daily.run(r.dsn, r.root, r.day, r.now(), account=r.account, clock=r.now, verify_only=True)
    assert result["status"] == "blocked"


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


@pytest.fixture
def installation(monkeypatch):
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
            yield pg, state, r


def test_scheduled_capture_restores_early_backup_before_inventory(installation, monkeypatch, capsys):
    pg, state, r = installation
    receipt = daily.receipt_path(r.root, r.day)
    (r.root / "reviews" / f"{r.day}.json").unlink()
    earlier = r.now() - timedelta(minutes=43)  # 16:17 in New York
    original = daily.Receipt.model_validate_json(receipt.read_bytes()).model_copy(update=dict(captured_at=earlier))
    receipt.write_bytes(original.encode())
    backup = local.backup(pg, state, REV, r.day)
    receipt.unlink()
    env = shadow_host.settings(state / "shadow.env")
    refresh = Mock(return_value=dict(status="classified", session=str(r.day)))
    monkeypatch.setattr(schedule.rc1_universe, "refresh_summary", refresh)
    lookup = Mock(wraps=local.retained_receipts)
    monkeypatch.setattr(local, "retained_receipts", lookup)

    now = earlier + timedelta(minutes=10)
    with ExitStack() as busy:
        schedule.rc1_rehearsal.lock_rehearsal(busy.enter_context(psycopg.connect(r.dsn, autocommit=True)))

        def wait(seconds):
            nonlocal now
            busy.close()
            now += timedelta(seconds=seconds)
            if now == earlier + timedelta(minutes=15):
                busy.enter_context(local._exclusive(state))

        def capture():
            return schedule.run_job(env, schedule.Mode.CAPTURE, clock=lambda: now, wait=wait)

        assert capture() == 0 and receipt.read_bytes() == original.encode()
    assert now == earlier + timedelta(minutes=20)
    assert local.backup(pg, state, REV, r.day) == backup
    assert capture() == 0 and lookup.call_count == 2
    run_daily = daily.run

    def disappear(*args, **kwargs):
        receipt.unlink()
        return run_daily(*args, **kwargs)

    with monkeypatch.context() as loss:
        loss.setattr(daily, "run", disappear)
        assert capture() == 1 and not receipt.exists()
    saved = state / "backups" / f"{r.day}-{backup['sha256']}"
    (saved / receipt.relative_to(state)).write_bytes(b"damaged")
    capsys.readouterr()
    assert capture() == 1 and not receipt.exists()
    assert json.loads(capsys.readouterr().err)["reason"] == "RC1_REPAIR_BACKUP_INVALID"
    refresh.assert_not_called()
    assert counts(r) == (1, 0, 0)


@pytest.mark.parametrize("store", [False, True])
def test_scheduled_capture_rejects_broken_publication_before_lookup(installation, monkeypatch, capsys, store):
    pg, state, r = installation
    assert recover(r, True)["replayed"] == 4
    receipt = daily.receipt_path(r.root, r.day)
    receipt.unlink()
    if store:
        assert not local.backup(pg, state, REV, r.day)["captured"]
    else:
        assert not (state / "backups").exists()
    r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET plan_digest='wrong' WHERE session=%s", (r.day,))
    env = shadow_host.settings(state / "shadow.env")
    forbidden = Mock(side_effect=AssertionError("broken publication"))
    monkeypatch.setattr(schedule.rc1_universe, "refresh_summary", forbidden)
    monkeypatch.setattr(local, "retained_receipts", forbidden)
    now = r.now() - timedelta(minutes=30)

    def blocked():
        capsys.readouterr()
        assert schedule.run_job(env, schedule.Mode.CAPTURE, clock=lambda: now, wait=forbidden) == 1
        assert json.loads(capsys.readouterr().err)["reason"] == "RC1_REPAIR_ORIGIN_INVALID"
        forbidden.assert_not_called()
        assert not receipt.exists()

    blocked()
    # A preparation still has to match its predecessor when its own close is absent.
    r.db.execute("DELETE FROM stocker_rebuild.rc1_publication WHERE session=%s", (r.day,))
    blocked()
    r.db.execute("DELETE FROM stocker_rebuild.rc1_publication")
    blocked()


@pytest.mark.parametrize("empty_store", [False, True])
def test_scheduled_capture_preserves_pinned_inventory_without_a_retained_copy(
        installation, monkeypatch, empty_store):
    _, state, r = installation
    assert recover(r, True)["replayed"] == 4
    if empty_store:
        (state / "backups").mkdir(mode=0o700)
    env = shadow_host.settings(state / "shadow.env")
    receipt = daily.receipt_path(r.root, r.day)
    original = daily.Receipt.model_validate_json(receipt.read_bytes())
    catalog = r.catalogs[r.day]
    key = UUID(int=1)
    entry = catalog.entries[key]
    missing = replace(entry, observed=r.day, decision=None)

    def reclassify(dsn, day):
        # A different answer may preserve every eligible symbol and the market digest.
        decision = entry.decision.model_copy(update=dict(composite="changed"))
        r.catalogs[day].entries[key] = replace(missing, decision=decision)
        return dict(status="classified", session=str(day))

    refresh = Mock(side_effect=reclassify)
    capture = Mock(wraps=daily.capture_day)
    evening = Mock(return_value=dict(status="projected", session=str(r.day)))
    monkeypatch.setattr(schedule.rc1_universe, "refresh_summary", refresh)
    monkeypatch.setattr(daily, "capture_day", capture)
    monkeypatch.setattr(schedule.rc1_rehearsal, "evening", evening)

    def scheduled(mode):
        now = r.now() - timedelta(minutes=44 if mode is schedule.Mode.AUTOMATIC else 43)
        return schedule.run_job(env, mode, clock=lambda: now, wait=Mock(side_effect=AssertionError))

    for published in (True, False):
        if not published:
            r.db.execute("DELETE FROM stocker_rebuild.rc1_publication WHERE session=%s", (r.day,))
        receipt.unlink()
        r.catalogs[r.day] = replace(catalog, entries=catalog.entries | {key: missing})
        evening.reset_mock()
        capture.reset_mock()
        assert scheduled(schedule.Mode.AUTOMATIC) == 1 and not receipt.exists()
        evening.assert_not_called()
        capture.assert_not_called()
        assert scheduled(schedule.Mode.CAPTURE) == 1 and not receipt.exists()
        r.catalogs[r.day] = catalog
        capture.reset_mock()
        assert scheduled(schedule.Mode.AUTOMATIC) == 0 and not receipt.exists()
        evening.assert_called_once()
        capture.assert_not_called()
        assert scheduled(schedule.Mode.CAPTURE) == 0
        assert capture.call_args.kwargs["expected"] == bytes.fromhex(original.input_sha256)
        assert daily.Receipt.model_validate_json(receipt.read_bytes()).catalog_sha256 == original.catalog_sha256
        refresh.assert_not_called()


@pytest.mark.parametrize("promoted", [False, True])
def test_scheduled_capture_rechecks_only_changed_generations_on_retry(installation, monkeypatch, promoted):
    pg, state, r = installation
    receipt = daily.receipt_path(r.root, r.day)
    now = r.now() - timedelta(minutes=30)
    original = daily.Receipt.model_validate_json(receipt.read_bytes()).model_copy(update=dict(captured_at=now))
    receipt.unlink()
    assert not local.backup(pg, state, REV, r.day)["captured"]
    env = shadow_host.settings(state / "shadow.env")
    refresh = Mock(side_effect=[dict(status="blocked", reason="RC1_FIGI_BUSY"),
                                dict(status="classified", session=str(r.day))])
    monkeypatch.setattr(schedule.rc1_universe, "refresh_summary", refresh)
    lookup = Mock(wraps=local.retained_receipts)
    monkeypatch.setattr(local, "retained_receipts", lookup)

    def wait(seconds):
        nonlocal now
        if promoted:
            receipt.write_bytes(original.encode())
            receipt.chmod(0o600)
            assert local.backup(pg, state, REV, r.day)["captured"]
            receipt.unlink()
        now += timedelta(seconds=seconds)

    assert schedule.run_job(env, schedule.Mode.CAPTURE, clock=lambda: now, wait=wait) == 0
    if promoted:
        assert receipt.read_bytes() == original.encode() and lookup.call_count == 2
        refresh.assert_called_once()
    else:
        assert daily.Receipt.model_validate_json(receipt.read_bytes()).captured_at == now
        assert refresh.call_count == 2 and lookup.call_count == 1


def test_repair_before_publication_restores_retained_receipts(installation, monkeypatch):
    pg, state, r = installation
    first = r.days[0]
    with monkeypatch.context() as mp:
        mp.setattr(execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
        assert recover(r, True)["reason"] == "RC1_OPENING_UNRESOLVED"
    assert counts(r) == (1, 1, 0)
    backup = local.backup(pg, state, REV, r.day)
    assert backup["published"] == str(r.origin) and backup["captured"]
    staged = daily.receipt_path(r.root, first)
    waiting = daily.receipt_path(r.root, r.day)
    original, current = staged.read_bytes(), waiting.read_bytes()
    staged.unlink()
    waiting.unlink()
    later = r.now() + timedelta(minutes=40)
    r.now = lambda: later
    forbidden = Mock(side_effect=AssertionError("repair cannot execute an opening or refresh a retained observation"))
    monkeypatch.setattr(execution, "run_simulated_open", forbidden)
    monkeypatch.setattr(repair.rc1_universe, "refresh_summary", forbidden)
    with local._exclusive(state):
        assert run(r, monkeypatch)["reason"] == "RC1_REPAIR_BACKUP_BUSY"
    assert not waiting.exists() and not staged.exists()
    change = "UPDATE stocker_rebuild.rc1_rehearsal SET input_digest=%s WHERE session=%s"
    r.db.execute(change, (bytes(32), first))
    result = run(r, monkeypatch)
    assert result["status"] == "blocked" and result["session"] == str(first)
    assert result["recovered"] == [str(r.day)] and waiting.read_bytes() == current
    assert not staged.exists()
    r.db.execute(change, (bytes.fromhex(daily.Receipt.model_validate_json(original).input_sha256), first))
    assert run(r, monkeypatch)["recovered"] == [str(first)]
    assert staged.read_bytes() == original and counts(r) == (1, 1, 0)
    assert local.backup(pg, state, REV, r.day) == backup
    forbidden.assert_not_called()


def test_prior_missing_receipt_alerts_despite_current_capture(installation, monkeypatch):
    from types import SimpleNamespace
    pg, state, r = installation
    assert recover(r, True)["replayed"] == 4
    daily.receipt_path(r.root, r.days[0]).unlink()
    result = local.backup(pg, state, REV, r.day)
    assert result["captured"] and result["missing_receipts"] == [str(r.days[0])]
    monkeypatch.setattr(local, "backup", Mock(return_value=result))
    monkeypatch.setattr(shadow_host, "inspect", Mock(return_value=({}, "pin")))
    args = SimpleNamespace(command="backup", state=state, revision=REV, pin="pin")
    report = recovery.command(args, r.now())
    assert report["status"] == "attention" and report["backup_verified"]
    assert report["reason"] == "RC1_DAILY_INCOMPLETE"


def test_source_and_drill_verify_published_input_pins(installation):
    pg, state, r = installation
    assert recover(r, True)["replayed"] == 4
    missing = daily.receipt_path(r.root, r.day)
    missing.unlink()
    backup = local.backup(pg, state, REV, r.day)
    assert not backup["captured"] and backup["missing_receipts"] == [str(r.day)] and not missing.exists()
    saved = state / "backups" / f"{r.day}-{backup['sha256']}"
    manifest = files.verify(saved, REV, backup["sha256"])
    change = "UPDATE stocker_rebuild.rc1_rehearsal SET input_digest=%s WHERE session=%s"
    for day in r.days[0], r.day:
        pin, = r.db.execute("SELECT input_digest FROM stocker_rebuild.rc1_rehearsal WHERE session=%s", (day,)).fetchone()
        for value in None, bytes(32):
            r.db.execute(change, (value, day))
            with pytest.raises(PlanningRefused):
                rc1_restart.verify_backup(r.db, r.account, r.day, r.day, source_root=r.root)
            with pytest.raises(PlanningRefused):
                local._recheck(state, manifest)
        r.db.execute(change, (pin, day))
    local._recheck(state, manifest)
    assert not missing.exists() and counts(r) == (5, 4, 20)


def test_exact_receipt_repair_preserves_next_backup(installation, monkeypatch):
    pg, state, r = installation
    assert recover(r, True)["replayed"] == 4
    day = r.days[0]
    receipt = daily.receipt_path(r.root, day)
    original = receipt.read_bytes()
    backup = local.backup(pg, state, REV, r.day)
    receipt.unlink()
    with local._exclusive(state):
        assert run(r, monkeypatch)["reason"] == "RC1_REPAIR_BACKUP_BUSY"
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
                local.retained_receipts(state, UUID(int=1), None, r.day, [day])
    with pytest.raises(ValueError):
        local.retained_receipts(state, UUID(int=1), r.day, r.day, [day])
