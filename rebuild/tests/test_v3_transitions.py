"""Exercise Sentinel changes through the real offline checkpoint and simulator journals."""

from datetime import date
from decimal import Decimal as D
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import execution, v3_allocation, v3_cycle
from stocker_batch.planning import PlanningRefused
from cli_helpers import crash_morning
from sentinel_cases import reading
from test_v3_recovery import following
from v3_cycle_case import OPEN, encode, seed


def reducing(db):
    first = v3_cycle.project(db, encode(seed(db, prior_leadership=.01)))
    assert first["plan"]["target_core_exposure"] == "0.55"
    db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (200)")
    db.execute("INSERT INTO stocker_sim.positions VALUES ('SNEX', 8)")
    db.execute("INSERT INTO stocker_sim.quotes VALUES ('SNEX', 100), ('NEW', 80), ('BIL', 100)")
    return first


def run(dsn, result):
    session = date.fromisoformat(result["plan"]["target_session"])
    return execution.run_simulated_open(dsn, session, v3_digest=result["plan_digest"])


def test_recover_reduction_then_keep_drift_and_shadow_independent(disposable_database, monkeypatch):
    dsn = disposable_database
    with psycopg.connect(dsn, autocommit=True) as db:
        first = reducing(db)
        raw = encode(following(first))
        crash_morning(dsn, OPEN, "sell_to_position", v3_digest=first["plan_digest"])
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (D("566.875"),)
        with pytest.raises(PlanningRefused):
            v3_cycle.project(db, raw)
        monkeypatch.setattr(v3_allocation, "transition", Mock(side_effect=AssertionError("resized again")))
        monkeypatch.setattr(execution, "sell_to_position", Mock(side_effect=AssertionError("duplicate sale")))
        db.execute("UPDATE stocker_sim.quotes SET price = 81 WHERE security_id = 'NEW'")
        assert run(dsn, first)["status"] == "blocked"
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (1,)
        db.execute("UPDATE stocker_sim.quotes SET price = 80 WHERE security_id = 'NEW'")
        result = run(dsn, first)
        sale, entry, bill = result["orders"]
        assert (sale["filled_shares"], sale["remaining_shares"]) == ("3.66875", "4.33125")
        assert (entry["filled_notional"], bill["filled_notional"]) == ("27.5", "450")
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (D("89.375"),)
        db.execute("UPDATE stocker_sim.quotes SET price = 125")
        assert run(dsn, first) == result
        for table, wrong in (("positions", "shares = 4"), ("fills", "proceeds = 1")):
            with db.transaction(force_rollback=True):
                db.execute(f"UPDATE stocker_sim.{table} SET {wrong} WHERE security_id = 'SNEX'")
                with pytest.raises(PlanningRefused):
                    v3_cycle.project(db, raw)
        second = v3_cycle.project(db, raw)
        assert D(second["plan"]["shadow_book"]["holdings"][0]["shares"]) == D("11.25")
        assert run(dsn, second)["status"] == "no_trade"
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (3,)


def test_unrepresentable_buy_prevents_first_sale(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        first = reducing(db)
        db.execute("UPDATE stocker_sim.quotes SET price = 97 WHERE security_id = 'BIL'")
        assert run(disposable_database, first)["reason"] == "UNREPRESENTABLE_BUY_SHARES"
        assert db.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (0,)
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (200,)


def test_defend_keep_model_running_then_reenter_current_names(disposable_database):
    dsn = disposable_database
    with psycopg.connect(dsn, autocommit=True) as db:
        history = [reading(date(2026, 7, day), damaged_breadth=.5) for day in range(13, 17)]
        data = seed(db, history=history)
        data["signals"].update(damaged_breadth=1, green_breadth=0, shadow_r5=-.06, spy_r20=-.02)
        first = v3_cycle.project(db, encode(data))
        assert first["plan"]["target_core_exposure"] == "0"
        db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (50)")
        db.execute("INSERT INTO stocker_sim.positions VALUES ('SNEX', 5.5), ('BIL', 4)")
        db.execute("INSERT INTO stocker_sim.quotes VALUES ('SNEX', 100), ('BIL', 100), ('NEW', 100)")
        crash_morning(dsn, OPEN, "buy_by_notional", v3_digest=first["plan_digest"])
        result = run(dsn, first)
        assert run(dsn, first) == result
        assert [o["security_id"] for o in result["orders"]] == ["SNEX", "BIL"]
        assert dict(db.execute("SELECT * FROM stocker_sim.positions")) == {"SNEX": 0, "BIL": 10}
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (0,)

        prior = first
        for i in range(12):
            next_close = following(prior)
            day = prior["plan"]["target_session"]
            next_close["signals"].update(session=day, shadow_r20=.01, recent_r20=.02, spy_r20=.02)
            next_close["market"]["session"] = day
            if i:
                next_close["market"].pop("quotes")
            if i == 1:
                with db.transaction(force_rollback=True):
                    db.execute("UPDATE stocker_sim.positions SET shares = .01 WHERE security_id = 'SNEX'")
                    with pytest.raises(PlanningRefused, match="Residual stock"):
                        v3_cycle.project(db, encode(next_close))
            prior = v3_cycle.project(db, encode(next_close))
            assert len(prior["plan"]["shadow_book"]["holdings"]) == 2
            if prior["plan"]["target_core_exposure"] != "0":
                break
            if not i:
                db.execute("UPDATE stocker_sim.positions SET shares = .01 WHERE security_id = 'SNEX'")
                assert run(dsn, prior)["reason"] == "V3_ACCOUNT_MISMATCH"
                db.execute("UPDATE stocker_sim.positions SET shares = 0 WHERE security_id = 'SNEX'")
            assert run(dsn, prior)["status"] == "no_trade"
        assert prior["plan"]["target_core_exposure"] == "1"
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (2,)
        restored = run(dsn, prior)
        assert run(dsn, prior) == restored
        sale, *buys = restored["orders"]
        assert (sale["security_id"], sale["filled_shares"]) == ("BIL", "10")
        assert {b["security_id"] for b in buys} == {"SNEX", "NEW"}
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (5,)


@pytest.mark.parametrize("submission,symbol", [("sell_to_position", "SNEX"), ("buy_by_notional", "NEW")])
def test_quote_change_after_intent_cannot_post_a_different_fill(disposable_database, monkeypatch, submission, symbol):
    dsn = disposable_database
    with psycopg.connect(dsn, autocommit=True) as db:
        first = reducing(db)
        submit = getattr(execution, submission)

        def move_price(*args):
            db.execute("UPDATE stocker_sim.quotes SET price = 125 WHERE security_id = %s", (symbol,))
            submit(*args)

        monkeypatch.setattr(execution, submission, move_price)
        result = run(dsn, first)
        assert db.execute("SELECT count(*) FROM stocker_sim.fills WHERE security_id = %s", (symbol,)).fetchone() == (0,)
        assert result["status"] == "blocked" and result["reason"] == "SIMULATED_QUOTE_CHANGED"
        assert run(dsn, first) == result
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (
            D("200") if symbol == "SNEX" else D("566.875"),)


def test_already_aligned_resize_still_requires_its_receipt(disposable_database):
    dsn = disposable_database
    with psycopg.connect(dsn, autocommit=True) as db:
        data = seed(db, prior_leadership=.01)
        del data["market"]["securities"]["NEW"]
        first = v3_cycle.project(db, encode(data))
        db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (116.875)")
        db.execute("INSERT INTO stocker_sim.positions VALUES ('SNEX', 4.33125), ('BIL', 4.5)")
        db.execute("INSERT INTO stocker_sim.quotes VALUES ('SNEX', 100), ('BIL', 100)")
        next_close = following(first)
        next_close["market"].pop("quotes")
        raw = encode(next_close)
        with pytest.raises(PlanningRefused):
            v3_cycle.project(db, raw)
        result = run(dsn, first)
        assert result["status"] == "no_trade" and result["orders"] == []
        db.execute("UPDATE stocker_sim.quotes SET price = 150 WHERE security_id = 'BIL'")
        assert run(dsn, first) == result
        assert db.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (0,)
        assert v3_cycle.project(db, raw)["status"] == "projected"
