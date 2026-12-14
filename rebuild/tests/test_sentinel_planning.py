"""Nominal offline allocations. No order may consume the projection."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import (
    disputes, execution, paper_open, postgres, sentinel_checkpoints as journal, sentinel_planning, sentinel_replay,
)
from stocker_batch.planning import PlanningRefused, closing_calendar, plan_close

from cli_helpers import run
from sentinel_cases import reading

FIXTURE = Path(__file__).parent / "fixtures" / "held-session.json"
DAY = date(2026, 11, 25)
OPEN = date(2026, 11, 27)


@pytest.fixture
def database(disposable_database):
    run(disposable_database, "init-db")
    return disposable_database


def snapshot(parent="origin", **signals):
    data = json.loads(FIXTURE.read_bytes())
    data["schema"] = "stocker.sentinel-close/1"
    data["prior"].update(controller_mode="sentinel", checkpoint_id=parent, peak_nav="1200")
    data["signals"] = reading(DAY, **signals).model_dump(mode="json", exclude={"shadow_drawdown", "shadow_nav"})
    return data


def close(db, data):
    return postgres.run_close(db, json.dumps(data).encode())


def seed(db):
    key = None
    for day in closing_calendar(DAY).sessions_in_range("2026-11-18", "2026-11-24").date:
        key, _ = journal.replay_close(db, reading(day, shadow_nav=1100, shadow_drawdown=1100 / 1200 - 1, damaged_breadth=.5), previous_id=key)
    return key


@pytest.mark.parametrize(("signals", "core", "stock", "bil", "cash"), [
    ({}, "1", "0.090000000000", "0", "0.910000000000"),
    (dict(recent_r20=-.1, spy_r20=0), "0.55", "0.049500000000", "0.45", "0.500500000000"),
    (dict(damaged_breadth=1, green_breadth=0, shadow_r5=-.06), "0", None, "1", "0.000000000000"),
])
def test_exposure_leaves_shadow_and_stop_unchanged(database, tmp_path, signals, core, stock, bil, cash):
    with psycopg.connect(database) as db:
        data = snapshot(seed(db), **signals)
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(data))
    result = json.loads(run(database, "plan-close", str(path)).stdout)
    assert result["status"] == "projected"
    plan = result["plan"]
    assert plan["target_session"] == OPEN.isoformat()
    assert plan["target_core_exposure"] == core
    assert plan["target_weights"] == ({"BRAVO": stock} if stock else {})
    assert Decimal(plan["bil_weight"]) == Decimal(bil)
    assert plan["cash_weight"] == cash
    assert plan["shadow_nav"] == "1000" and plan["shadow_cash"] == "878.5"
    assert plan["shadow_exits"] == {"ALPHA": "4.5"}
    assert plan["holdings"] == json.loads((FIXTURE.parent / "legacy-held-session.expected.json").read_bytes())["plan"]["holdings"]
    assert "buys" not in plan and "exits" not in plan
    with psycopg.connect(database) as db:
        row = db.execute(f"SELECT checkpoint_id, payload FROM {journal.TABLE} WHERE session = %s", (DAY,)).fetchone()
        assert row[0] == plan["sentinel_checkpoint_id"]
        record = json.loads(row[1])
        assert record["observation"]["shadow_nav"] == 1000
        assert record["observation"]["shadow_drawdown"] == 1000 / 1200 - 1
        assert record["decision"]["target"] == core
        assert paper_open.load_plan(db, None, OPEN, result["request_id"])["reason"] == "INVALID_SAVED_PLAN"
    assert execution.run_simulated_open(database, OPEN)["reason"] == "INVALID_SAVED_PLAN"


def test_pending_admission_scaled_before_flooring_and_never_executable(database):
    data = snapshot(recent_r20=-.1, spy_r20=0)
    data["prior"]["positions"]["ALPHA"].update(peak_signal_close="7", sessions_held=4)
    data["prior"]["cash"] = "879.5"
    data["snapshot"]["closes"]["NEW"] = {"raw": "10", "signal": "10"}
    data["admission_candidate"] = "NEW"
    with psycopg.connect(database) as db:
        plan = close(db, data)["plan"]
        assert plan["shadow_buys"] == {"NEW": "50.05"} and "buys" not in plan
        assert "NEW" not in plan["holdings"]
        weights = {k: Decimal(v) for k, v in plan["target_weights"].items()}
        assert weights.keys() == {"ALPHA", "BRAVO", "NEW"}
        for name, value in {"ALPHA": "31.5", "BRAVO": "90", "NEW": "50.05"}.items():
            assert weights[name] * 1001 <= Decimal(value) * Decimal(".55") < (weights[name] + Decimal("1e-12")) * 1001
        assert sum(weights.values()) + Decimal(plan["cash_weight"]) + Decimal(plan["bil_weight"]) == 1


def test_invalid_or_untrusted_input_cannot_advance_either_journal(database):
    with psycopg.connect(database, autocommit=True) as db:
        for field in ("recent_r20", "shadow_nav", "shadow_drawdown", "target", "session", "checkpoint_id"):
            data = snapshot()
            if field == "checkpoint_id":
                del data["prior"][field]
            elif field == "recent_r20":
                del data["signals"][field]
            else:
                data["signals"][field] = "2026-11-24" if field == "session" else 1
            assert close(db, data)["status"] == "blocked"
        assert close(db, snapshot("0" * 64))["reason"] == "SENTINEL_PREDECESSOR_MISMATCH"
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (0,)
        assert db.execute(f"SELECT count(target_session) FROM {postgres.TABLE}").fetchone() == (0,)
        db.execute("INSERT INTO stocker_rebuild.paper_account (account_id) VALUES (gen_random_uuid())")
        assert close(db, snapshot())["reason"] == "SENTINEL_OFFLINE_REQUIRED"


def test_full_risk_planner_cannot_silently_ignore_a_sentinel_request():
    data = snapshot()
    data["prior"]["peak_nav"] = "1020"
    with pytest.raises(PlanningRefused, match="Sentinel"):
        plan_close(sentinel_planning.SentinelInput.model_validate(data))


def test_invalid_signals_cannot_dispute_a_published_plan(database):
    with psycopg.connect(database, autocommit=True) as db:
        original = postgres.run_close(db, FIXTURE.read_bytes())
        assert original["status"] == "planned"
        for change in ({"target": .55}, {"stops20": False}, {"session": "2026-11-24"}, {"shadow_nav": 500}):
            data = snapshot()
            data["signals"].update(change)
            assert close(db, data)["reason"] == "INVALID_INPUT"
            assert not disputes.held(db, OPEN)
        assert postgres.run_close(db, FIXTURE.read_bytes()) == original
        # A valid competing close still requires review.
        assert close(db, snapshot())["reason"] == "SESSION_ALREADY_PLANNED"
        assert disputes.held(db, OPEN)


def test_unrepresentable_signal_is_refused_before_postgres_json_conversion(database):
    with psycopg.connect(database, autocommit=True) as db:
        data = snapshot()
        data["signals"]["recent_r20"] = "\x00"
        result = close(db, data)
        assert result["status"] == "blocked" and result["reason"] == "INVALID_INPUT"
        assert close(db, data) == result
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (0,)
        # JSONB normalizes the sign of zero. An unchanged valid retry must still work.
        valid = snapshot(recent_r20=-0.0)
        projected = close(db, valid)
        assert projected["status"] == "projected" and close(db, valid) == projected


def test_publication_rolls_back_and_unchanged_retry_skips_work(database, monkeypatch):
    data = snapshot()
    with psycopg.connect(database, autocommit=True) as db:
        with monkeypatch.context() as patch:
            patch.setattr(postgres, "save_result", Mock(side_effect=RuntimeError("crash before plan commit")))
            with pytest.raises(RuntimeError, match="crash"):
                close(db, data)
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (0,)
        result = close(db, data)
        assert result["status"] == "projected"
        monkeypatch.setattr(sentinel_replay, "advance_verified", Mock(side_effect=AssertionError("duplicate transition")))
        monkeypatch.setattr(postgres, "next_trading_session", Mock(side_effect=AssertionError("duplicate calendar")))
        assert close(db, data) == result
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (1,)
        assert db.execute(f"SELECT count(*) FROM {postgres.TABLE}").fetchone() == (1,)


def test_missing_parent_can_arrive_later_and_a_wrong_peak_cannot_restore_full_risk(database, monkeypatch):
    with psycopg.connect(database, autocommit=True) as db:
        with db.transaction(force_rollback=True):
            parent = seed(db)
        data = snapshot(parent, recent_r20=-.1, spy_r20=0)
        assert close(db, data)["reason"] == "SENTINEL_PREDECESSOR_MISMATCH"
        assert seed(db) == parent
        wrong = snapshot(parent, recent_r20=-.1, spy_r20=0)
        wrong["prior"]["peak_nav"] = "1100"
        assert close(db, wrong)["reason"] == "SENTINEL_PEAK_MISMATCH"
        assert close(db, snapshot(parent, shadow_r5=None))["reason"] == "SENTINEL_OBSERVATION_INVALID"
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (5,)
        # A standalone close with the same measurements must be reusable.
        observation = reading(DAY, shadow_nav=1000, shadow_drawdown=1000 / 1200 - 1, recent_r20=-.1, spy_r20=0)
        key, _ = journal.replay_close(db, observation, previous_id=parent)
        monkeypatch.setattr(sentinel_replay, "advance_verified", Mock(side_effect=AssertionError("second advance")))
        result = close(db, data)
        assert result["plan"]["sentinel_checkpoint_id"] == key
        assert result["plan"]["target_core_exposure"] == "0.55"
        assert close(db, snapshot(parent))["reason"] == "SESSION_ALREADY_PLANNED"
        assert close(db, data) == result


def test_retry_rejects_damaged_evidence_without_replanning(database):
    with psycopg.connect(database, autocommit=True) as db:
        result = close(db, snapshot())
        assert result["status"] == "projected"
        for change in (
            f"UPDATE {postgres.TABLE} SET frozen_input = '{{}}'",
            f"UPDATE {postgres.TABLE} SET frozen_input = jsonb_set(frozen_input, '{{signals,stops20}}', 'false')",
            f"UPDATE {postgres.TABLE} SET frozen_input = jsonb_set(frozen_input, '{{signals,stops20}}', '0.0')",
            f"UPDATE {postgres.TABLE} SET result = jsonb_set(result, '{{plan,target_core_exposure}}', '0')",
            f"UPDATE {postgres.TABLE} SET target_session = '2026-11-30'",
            f"UPDATE {journal.TABLE} SET session = '2026-11-24'",
            f"UPDATE {journal.TABLE} SET payload = 'invalid'",
            f"DELETE FROM {journal.TABLE}",
        ):
            with db.transaction(force_rollback=True):
                db.execute(change)
                assert close(db, snapshot())["reason"] == "SENTINEL_PROJECTION_INVALID", change
        assert close(db, snapshot()) == result


def test_competing_planners_mark_the_book_and_advance_sentinel_once(database, monkeypatch):
    mark = Mock(wraps=sentinel_planning.mark_close)
    advance = Mock(wraps=sentinel_replay.advance_verified)
    monkeypatch.setattr(sentinel_planning, "mark_close", mark)
    monkeypatch.setattr(sentinel_replay, "advance_verified", advance)
    ready = Barrier(2, timeout=10)

    def worker(_):
        with psycopg.connect(database) as db:
            ready.wait()
            return close(db, snapshot())

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = workers.map(worker, range(2))
    assert first == second and first["status"] == "projected"
    mark.assert_called_once()
    advance.assert_called_once()


def test_standalone_current_close_cannot_bypass_the_starting_peak_check(database):
    with psycopg.connect(database, autocommit=True) as db:
        parent = seed(db)
        wrong = snapshot(parent, recent_r20=-.1, spy_r20=0)
        wrong["prior"]["peak_nav"] = "1100"
        observation = reading(DAY, shadow_nav=1000, shadow_drawdown=1000 / 1100 - 1, recent_r20=-.1, spy_r20=0)
        _, standalone = journal.replay_close(db, observation, previous_id=parent)
        assert standalone.target == 1
        assert close(db, wrong)["reason"] == "SENTINEL_PEAK_MISMATCH"
        assert db.execute(f"SELECT count(target_session) FROM {postgres.TABLE}").fetchone() == (0,)
