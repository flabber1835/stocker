"""Only the requested V3 projection can fund this simulated admission."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import execution, postgres, v3_cycle
from v3_cycle_case import OPEN, PRIOR, encode, fund, seed


def test_only_exact_projection_can_submit_once(disposable_database, monkeypatch):
    dsn = disposable_database
    with psycopg.connect(dsn, autocommit=True) as db:
        result = v3_cycle.project(db, encode(seed(db)))
        digest = result["plan_digest"]
        fund(db)
        submit = Mock(wraps=execution.buy_by_notional)
        monkeypatch.setattr(execution, "buy_by_notional", submit)

        def run(value=digest, session=OPEN):
            return execution.run_simulated_open(dsn, session, v3_digest=value)

        assert run(None)["reason"] == run(session=PRIOR)["reason"] == "INVALID_SAVED_PLAN"
        assert run(result["request_id"])["reason"] == "V3_PROJECTION_MISMATCH"
        db.execute("INSERT INTO stocker_sim.positions VALUES ('NEW', 1)")
        assert run()["reason"] == "V3_POSITION_EXISTS"
        db.execute("UPDATE stocker_sim.positions SET shares = 0 WHERE security_id = 'NEW'")
        assert db.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (0,)
        submit.assert_not_called()

        barrier = Barrier(2)

        def race(_):
            barrier.wait(timeout=10)
            return run()

        with ThreadPoolExecutor(max_workers=2) as workers:
            a, b = workers.map(race, range(2))
        assert a == b and a["status"] == "reconciled"
        assert a["client_order_id"] == "sim-" + result["request_id"]
        assert (a["filled_notional"], a["filled_shares"]) == ("27.5", "0.34375")
        monkeypatch.setattr(execution, "find_outcome", Mock(side_effect=AssertionError("looked up again")))
        assert run() == a and submit.call_count == 1
        assert run("0" * 64)["status"] == "blocked"
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (77,)
        assert dict(db.execute("SELECT * FROM stocker_sim.positions")) == {
            "SNEX": Decimal("6.1875"), "BIL": 5, "NEW": Decimal(".34375")}
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (1,)
        db.execute(f"UPDATE {execution.INTENTS} SET result = result - 'notional'")
        assert run()["reason"] == "V3_INTENT_MISMATCH"
        assert submit.call_count == 1


@pytest.mark.parametrize("case", ["input", "exposure", "exit", "uncredited"])
def test_refuse_damaged_projection_mixed_orders_or_unavailable_cash(disposable_database, case):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        data = seed(db)
        if case == "exit":
            data["market"]["signals"]["SNEX"] = "60"
        key = v3_cycle.project(db, encode(data))["plan_digest"]
        fund(db, "27.49")
        if case == "input":
            db.execute(f"UPDATE {postgres.TABLE} SET frozen_input = '{{}}'")
        if case == "exposure":
            db.execute(f"UPDATE {postgres.TABLE} SET result = result #- '{{plan,bil_weight}}'")
        result = execution.run_simulated_open(disposable_database, OPEN, v3_digest=key)
        expected = {"input": "V3_PROJECTION_MISMATCH", "exposure": "SENTINEL_PROJECTION_INVALID",
                    "exit": "V3_SINGLE_BUY_REQUIRED", "uncredited": "INSUFFICIENT_CASH"}
        assert result["status"] == "blocked" and result["reason"] == expected[case]
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (Decimal("27.49"),)
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (0,)
        assert db.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (int(case == "uncredited"),)


def test_competing_seed_holds_first_order_until_review(disposable_database, monkeypatch):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        data = seed(db)
        original = v3_cycle.project(db, encode(data))
        fund(db)
        monkeypatch.setattr(v3_cycle, "_advance", Mock(side_effect=AssertionError("recomputed")))
        data["market"]["signals"]["SNEX"] = "104"
        conflict = v3_cycle.project(db, encode(data))
        assert conflict["reason"] == "SESSION_ALREADY_PLANNED"
        assert v3_cycle.project(db, encode(data)) == conflict
        result = execution.run_simulated_open(disposable_database, OPEN, v3_digest=original["plan_digest"])
        assert result["reason"] == "PLAN_DISPUTED"
        assert db.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (0,)
