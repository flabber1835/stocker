"""Recover missed simulator inputs without manufacturing past listing observations."""

from datetime import timedelta
import json
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from deploy import rc1_files
from stocker_batch import execution, rc1_daily as daily, rc1_repair as repair
from stocker_batch.planning import PlanningRefused
from test_figi_cache import journal as journal
from test_rc1_daily import DAY, START, job, prices, provided as provided
from test_rc1_restart import counts, recover, sealed as sealed, sealed_history


LATER = START + timedelta(days=1)


def test_recover_only_original_directory_and_record_actual_completion(provided, journal, tmp_path, monkeypatch):
    clock = Mock()
    clock.now.return_value = LATER + timedelta(hours=1)
    monkeypatch.setattr(daily, "datetime", clock)
    provided.historical_rows.side_effect = lambda symbols, days, mode, close: prices(symbols, days, "raw", close)
    with psycopg.connect(journal, autocommit=True) as db:
        with pytest.raises(PlanningRefused):
            daily.recover_day(db, tmp_path, DAY, LATER, clock=lambda: LATER)
        provided.historical_rows.assert_not_called()
        job.rc1_universe.observe(journal, DAY)
        with pytest.raises(PlanningRefused):
            daily.recover_day(db, tmp_path, DAY, START, clock=lambda: START)
        with pytest.raises(PlanningRefused):
            daily.capture_day(db, tmp_path, DAY, LATER, clock=lambda: LATER)
        stamp = LATER + timedelta(seconds=17)
        pair = daily.recover_day(db, tmp_path, DAY, LATER, clock=lambda: stamp)
        path = daily.receipt_path(tmp_path, DAY)
        receipt = daily.Receipt.model_validate_json(path.read_bytes())
        assert receipt.session == DAY and receipt.captured_at == stamp and receipt.version == "rc1-daily-recovered-1"
        assert f"daily/{DAY}.json" in rc1_files.captures(tmp_path, sealed=False)
        provided.historical_rows.side_effect = AssertionError("no more downloads")
        assert daily.verify_day(db, tmp_path, DAY) == pair
        assert daily.recover_day(db, tmp_path, DAY, LATER, clock=lambda: stamp) == pair
        for change in (dict(version="rc1-daily-1"), dict(captured_at=START),
                       dict(captured_at=LATER + timedelta(days=1))):
            changed = receipt.model_copy(update=change).encode()
            path.write_bytes(changed)
            with pytest.raises(PlanningRefused):
                daily.recover_day(db, tmp_path, DAY, LATER, clock=lambda: stamp)
            assert path.read_bytes() == changed


def test_later_split_does_not_silently_change_prices(provided, journal, tmp_path):
    job.rc1_universe.observe(journal, DAY)
    with psycopg.connect(journal, autocommit=True) as db:
        with pytest.raises(PlanningRefused) as stopped:
            daily.recover_day(db, tmp_path, DAY, LATER, clock=lambda: LATER)
        assert stopped.value.reason == "RC1_PRICE_BASIS_CONFLICT"
        assert not daily.receipt_path(tmp_path, DAY).exists()


def run(r, monkeypatch, **extra):
    # Only the test cluster's socket differs from the private deployment.
    monkeypatch.setattr(job, "_configured", lambda env: True)
    env = dict(STOCKER_PLANNING_DSN=r.dsn, STOCKER_RC1_DIRECTORY=str(r.root),
               STOCKER_RC1_SHADOW_ACCOUNT=str(r.account))
    return repair.repair(env | extra, clock=r.now)


def test_ordered_replay_after_interrupted_receipts_resumes_in_bounded_passes(sealed, monkeypatch):
    r = sealed
    for day in r.days[:3]:
        daily.receipt_path(r.root, day).unlink()
    monkeypatch.setattr(repair, "MAX_OLDER", 2)
    first = run(r, monkeypatch)
    assert first["recovered"] == list(map(str, r.days[:2]))
    assert first["reason"] == "RC1_REPAIR_PENDING"
    assert counts(r) == (1, 0, 0)
    assert run(r, monkeypatch)["recovered"] == [str(r.days[2])]
    assert run(r, monkeypatch)["recovered"] == []
    assert recover(r, True)["replayed"] == 4 and counts(r) == (5, 4, 20)
    assert recover(r, True)["replayed"] == 0


@pytest.mark.parametrize("budget", [1, 5])
def test_persistent_older_failures_do_not_starve_the_next_gap(disposable_database, tmp_path, monkeypatch, budget):
    monkeypatch.setattr(repair, "MAX_OLDER", budget)
    with sealed_history(disposable_database, tmp_path, monkeypatch, sessions=budget + 2) as r:
        blocked, ready = r.days[:budget], r.days[budget]
        for day in [*blocked, ready]:
            daily.receipt_path(r.root, day).unlink()
        attempts = []
        original = daily.recover_day

        def delayed(db, root, day, *args, **kw):
            attempts.append(day)
            if day in blocked:
                raise PlanningRefused("RC1_PRICE_BASIS_CONFLICT", "Check historical split basis")
            return original(db, root, day, *args, **kw)

        monkeypatch.setattr(daily, "recover_day", delayed)
        first = run(r, monkeypatch)
        assert attempts == blocked and first["reason"] == "RC1_PRICE_BASIS_CONFLICT"
        attempts.clear()
        second = run(r, monkeypatch)
        assert attempts == [ready, *blocked[:-1]]
        assert second["recovered"] == [str(ready)] and second["session"] == str(blocked[0])
        assert second["status"] == "blocked" and recover(r, True)["replayed"] == 0
        assert counts(r) == (1, 0, 0)
        assert repair.CURSOR not in rc1_files.captures(r.root, sealed=False)
        monkeypatch.setattr(daily, "recover_day", original)
        assert run(r, monkeypatch)["recovered"] == list(map(str, blocked))
        assert run(r, monkeypatch)["status"] == "complete"


def test_today_survives_older_hole_and_account_conflict_is_read_only(sealed, monkeypatch):
    r = sealed
    for day in (r.days[0], r.days[1], r.day):
        daily.receipt_path(r.root, day).unlink()
    read = daily.rc1_collect.figi_cache.read
    monkeypatch.setattr(daily.rc1_collect.figi_cache, "read", lambda db, day: None if day == r.days[0] else read(db, day))
    refresh = Mock(return_value=dict(status="classified", session=str(r.day)))
    monkeypatch.setattr(job.rc1_universe, "refresh_summary", refresh)
    denied = run(r, monkeypatch, STOCKER_RC1_SHADOW_ACCOUNT=str(UUID(int=77)))
    assert denied["reason"] == "RC1_REPAIR_ORIGIN_INVALID" and not denied["recovered"]
    refresh.assert_not_called()
    result = run(r, monkeypatch)
    refresh.assert_called_once_with(r.dsn, r.day)
    assert result["session"] == str(r.days[0]) and result["status"] == "blocked"
    assert result["recovered"] == [str(r.day), str(r.days[1])]
    assert not daily.receipt_path(r.root, r.days[0]).exists()
    assert recover(r, True)["status"] == "blocked" and counts(r) == (1, 0, 0)


def test_prepared_day_never_refetches_missing_prices(sealed, monkeypatch):
    r = sealed
    monkeypatch.setattr(execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
    assert recover(r, True)["reason"] == "RC1_OPENING_UNRESOLVED"
    daily.receipt_path(r.root, r.days[0]).unlink()
    for batch in r.root.glob("*.gz"):
        batch.unlink()
    result = run(r, monkeypatch)
    assert result["session"] == str(r.days[0]) and result["reason"] == "RC1_PRICE_CAPTURE_MISSING"
    assert result["recovered"] == [] and counts(r) == (1, 1, 0)


def test_invalid_host_is_sanitized(monkeypatch, capsys):
    assert repair.run({"STOCKER_PAPER_DSN": "never show"}) == 1
    assert json.loads(capsys.readouterr().err)["reason"] == "RC1_SHADOW_CONFIGURATION_INVALID"


def test_morning_after_publication_reuses_pinned_files_only(sealed, monkeypatch):
    r = sealed
    assert recover(r, True)["status"] == "ready"
    path = daily.receipt_path(r.root, r.day)
    path.unlink()
    now = r.now() + timedelta(hours=15)
    r.now = lambda: now
    result = run(r, monkeypatch)
    assert result["status"] == "complete" and result["recovered"] == [str(r.day)]
    assert daily.Receipt.model_validate_json(path.read_bytes()).captured_at == now
    assert counts(r) == (5, 4, 20)
