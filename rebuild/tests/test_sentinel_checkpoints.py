"""Offline checkpoint continuity across workers and retries."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
from threading import Barrier
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import paper_coordination, sentinel_checkpoints as journal, sentinel_replay
from stocker_batch.planning import PlanningRefused, closing_calendar

from cli_helpers import run
from sentinel_cases import january_case, reading


@pytest.fixture
def database(disposable_database):
    run(disposable_database, "init-db")
    return disposable_database


def test_new_process_preserves_divergence_when_the_trigger_is_gone(database, tmp_path):
    start = reading(date(2026, 10, 15), shadow_drawdown=-.10, recent_r20=-.085, spy_r20=0)
    following = reading(date(2026, 10, 16))
    assert sentinel_replay.advance(closing_calendar(following.session), None, following).target == 1
    path = tmp_path / "close.json"

    def worker(observation, *args):
        path.write_text(observation.model_dump_json())
        return json.loads(run(database, "replay-sentinel", str(path), *args).stdout)

    first = worker(start, "--origin")
    second = worker(following, "--after", first["checkpoint_id"])
    assert second["next_open"] == "2026-10-19"
    assert first["target"] == second["target"] == "0.55"
    assert first["checkpoint_id"] != second["checkpoint_id"]
    assert worker(start, "--origin") == first
    assert worker(following, "--after", first["checkpoint_id"]) == second
    with psycopg.connect(database) as db:
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (2,)
        assert db.execute("SELECT count(*) FROM stocker_rebuild.close_runs").fetchone() == (0,)


def test_copied_observation_cannot_save_a_decision_its_inputs_would_not_produce(database, monkeypatch):
    original = reading(date(2026, 10, 15), shadow_drawdown=-.10, recent_r20=None, spy_r20=0)
    transition = Mock(wraps=sentinel_replay.advance)
    monkeypatch.setattr(sentinel_replay, "advance", transition)
    with psycopg.connect(database, autocommit=True) as db:
        # model_copy bypasses field validation. Negative infinity triggers the
        # divergence cap but JSON would record it as a missing leadership return.
        for updates in ({"recent_r20": float("-inf")}, {"damaged_breadth": -.1}):
            with pytest.raises(ValueError):
                journal.replay_close(db, original.model_copy(update=updates), previous_id=None)
        transition.assert_not_called()
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (0,)
        _, result = journal.replay_close(db, original, previous_id=None)
        assert result.target == 1
        transition.assert_called_once()


def test_cli_rejects_two_predecessors_even_if_the_last_one_matches(database, tmp_path):
    with psycopg.connect(database) as db:
        key, _ = journal.replay_close(db, reading(date(2008, 1, 18)), previous_id=None)
    path = tmp_path / "close.json"
    path.write_text(reading(date(2008, 1, 22)).model_dump_json())
    run(database, "replay-sentinel", str(path), "--after", "0" * 64, "--after", key, exit_code=2)
    with psycopg.connect(database) as db:
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (1,)


def test_every_restored_decision_matches_uninterrupted_stress_and_recovery(database):
    calendar = closing_calendar(date(2008, 1, 15))
    previous_id = uninterrupted = None
    targets = set()
    with psycopg.connect(database, autocommit=True) as db:
        for day in calendar.sessions_in_range("2008-01-08", "2008-05-16").date:
            observation = january_case(day)
            if day == date(2008, 1, 15):
                observation = reading(day, damaged_breadth=9 / 13)
            expected = sentinel_replay.advance(calendar, uninterrupted, observation)
            uninterrupted = expected.checkpoint
            key, result = journal.replay_close(db, observation, previous_id=previous_id)
            assert result == expected
            targets.add(result.target)
            previous_id = key
    assert targets == {0, 1}


def test_refuse_paper_journal_even_if_offline_tables_exist(database):
    observation = reading(date(2008, 1, 18))
    with psycopg.connect(database, autocommit=True) as db:
        def refuse():
            with pytest.raises(PlanningRefused) as error:
                journal.replay_close(db, observation, previous_id=None)
            assert error.value.reason == "SENTINEL_OFFLINE_REQUIRED"

        db.execute("INSERT INTO stocker_rebuild.paper_account (account_id) VALUES (gen_random_uuid())")
        refuse()
        db.execute("DELETE FROM stocker_rebuild.paper_account")
        paper_coordination.initialize(db)
        refuse()
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (0,)


@pytest.mark.parametrize("isolation", [psycopg.IsolationLevel.REPEATABLE_READ, psycopg.IsolationLevel.SERIALIZABLE])
def test_old_snapshot_cannot_repeat_work_or_miss_paper_binding(database, monkeypatch, isolation):
    observation = reading(date(2008, 1, 18))
    with psycopg.connect(database) as worker:
        worker.isolation_level = isolation
        worker.execute(f"SELECT session FROM {journal.TABLE}").fetchall()
        with psycopg.connect(database) as winner:
            if isolation == psycopg.IsolationLevel.REPEATABLE_READ:
                saved = journal.replay_close(winner, observation, previous_id=None)
            else:
                winner.execute("INSERT INTO stocker_rebuild.paper_account (account_id) VALUES (gen_random_uuid())")

        transition = Mock(wraps=sentinel_replay.advance)
        monkeypatch.setattr(sentinel_replay, "advance", transition)
        with pytest.raises(PlanningRefused) as error:
            journal.replay_close(worker, observation, previous_id=None)
        assert error.value.reason == "SENTINEL_FRESH_TRANSACTION_REQUIRED"
        worker.rollback()
        if isolation == psycopg.IsolationLevel.REPEATABLE_READ:
            assert journal.replay_close(worker, observation, previous_id=None) == saved
        else:
            with pytest.raises(PlanningRefused) as error:
                journal.replay_close(worker, observation, previous_id=None)
            assert error.value.reason == "SENTINEL_OFFLINE_REQUIRED"
            assert worker.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (0,)
        transition.assert_not_called()


def test_cli_requires_explicit_origin_and_one_unambiguous_observation(database, tmp_path):
    path = tmp_path / "close.json"
    observation = reading(date(2008, 1, 18)).model_dump_json()
    path.write_text(observation)
    run(database, "replay-sentinel", str(path), exit_code=2)
    for extra in ('"target":1', '"shadow_r20":0.5'):
        path.write_text(observation[:-1] + "," + extra + "}")
        result = run(database, "replay-sentinel", str(path), "--origin", exit_code=1)
        assert json.loads(result.stdout)["reason"] == "SENTINEL_OBSERVATION_INVALID"
    with psycopg.connect(database) as db:
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (0,)


def test_wrong_history_gap_conflict_and_incompatible_version_fail_closed(database, monkeypatch):
    start = reading(date(2008, 1, 18))
    following = reading(date(2008, 1, 22))
    with psycopg.connect(database, autocommit=True) as db:
        def refuse(observation, parent, reason):
            with pytest.raises(PlanningRefused) as error:
                journal.replay_close(db, observation, previous_id=parent)
            assert error.value.reason == reason

        refuse(following, "0" * 64, "SENTINEL_PREDECESSOR_MISMATCH")
        key, _ = journal.replay_close(db, start, previous_id=None)
        refuse(reading(date(2008, 1, 17)), None, "SENTINEL_CLOSE_CONFLICT")
        refuse(start, key, "SENTINEL_CLOSE_CONFLICT")
        refuse(reading(start.session, spy_r20=.02), None, "SENTINEL_CLOSE_CONFLICT")
        refuse(following, None, "SENTINEL_PREDECESSOR_MISMATCH")
        refuse(following, "0" * 64, "SENTINEL_PREDECESSOR_MISMATCH")
        refuse(reading(date(2008, 1, 23)), key, "SESSION_GAP")
        with monkeypatch.context() as patch:
            patch.setattr(journal, "VERSION", "other-rules")
            refuse(start, None, "SENTINEL_CHECKPOINT_INVALID")
            refuse(following, key, "SENTINEL_CHECKPOINT_INVALID")
        # Even a well-formed record with just the latch flipped is no longer the pinned state.
        db.execute(f"""UPDATE {journal.TABLE}
                       SET payload = convert_to(replace(convert_from(payload, 'UTF8'),
                           '"divergence":false', '"divergence":true'), 'UTF8')""")
        refuse(start, None, "SENTINEL_CHECKPOINT_INVALID")
        refuse(following, key, "SENTINEL_CHECKPOINT_INVALID")
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (1,)


def test_concurrent_retry_advances_only_once_and_rollback_leaves_no_close(database, monkeypatch):
    observation = reading(date(2008, 1, 18))
    with psycopg.connect(database, autocommit=True) as db:
        with pytest.raises(RuntimeError, match="interrupt"):
            with db.transaction():
                expected = journal.replay_close(db, observation, previous_id=None)
                raise RuntimeError("interrupt before commit")
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (0,)

    transition = Mock(wraps=sentinel_replay.advance)
    monkeypatch.setattr(sentinel_replay, "advance", transition)
    start = Barrier(2, timeout=10)

    def worker(_):
        with psycopg.connect(database) as db:
            start.wait()
            return journal.replay_close(db, observation, previous_id=None)

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert list(workers.map(worker, range(2))) == [expected, expected]
    transition.assert_called_once()
    with psycopg.connect(database) as db:
        assert journal.replay_close(db, observation, previous_id=None) == expected
        transition.assert_called_once()
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (1,)
