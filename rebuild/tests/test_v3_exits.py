from decimal import Decimal as D
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import execution, v3_cycle, wealth_v3
from stocker_batch.planning import PlanningRefused
from cli_helpers import crash_morning
from v3_cycle_case import OPEN, encode, fund, seed, signals


def prepare(db, *, exit):
    data = seed(db)
    del data["market"]["securities"]["NEW"]
    if exit:
        data["market"]["signals"]["SNEX"] = "60"
    result = v3_cycle.project(db, encode(data))
    fund(db)
    market = dict(session=OPEN.isoformat(), securities=data["market"]["securities"],
                  signals={"SNEX": "105"}, quotes={"SNEX": dict(raw_open="68", signal_open="102")})
    raw = encode(dict(source="synthetic", prior_request_id=result["request_id"],
                      prior_digest=result["plan_digest"], market=market, signals=signals(OPEN)))
    return result["plan_digest"], raw


def test_quiet_open_has_its_own_receipt_and_ignores_price_drift(disposable_database, monkeypatch):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        digest, raw = prepare(db, exit=False)
        db.execute("UPDATE stocker_sim.quotes SET price = 90")
        with pytest.raises(PlanningRefused, match="quiet"):
            v3_cycle.project(db, raw)
        receipt = execution.run_simulated_open(disposable_database, OPEN, v3_digest=digest)
        assert receipt["status"] == "no_trade" and receipt["plan_request_id"]
        monkeypatch.setattr(execution, "record_preflight", Mock(side_effect=AssertionError("duplicate receipt")))
        assert execution.run_simulated_open(disposable_database, OPEN, v3_digest=digest) == receipt
        with db.transaction(force_rollback=True):
            db.execute(f"UPDATE {execution.PREFLIGHT} SET result = result - 'plan_request_id'")
            with pytest.raises(PlanningRefused, match="quiet"):
                v3_cycle.project(db, raw)
        book = wealth_v3.Book.model_validate(v3_cycle.project(db, raw)["plan"]["shadow_book"])
        assert book.cash == D("212.5") and book.holdings[0].age == 5
        assert db.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (0,)
        assert db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id = 'SNEX'").fetchone() == (D("6.1875"),)


def test_restart_confirms_exact_account_exit_then_sells_shadow_lot(disposable_database, monkeypatch):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        digest, raw = prepare(db, exit=True)
        crash_morning(disposable_database, OPEN, "sell_full_position", v3_digest=digest)
        with pytest.raises(PlanningRefused):
            v3_cycle.project(db, raw)
        monkeypatch.setattr(execution, "sell_full_position", Mock(side_effect=AssertionError("duplicate sale")))
        result = execution.run_simulated_open(disposable_database, OPEN, v3_digest=digest)
        assert result["status"] == "reconciled" and result["filled_shares"] == "6.1875"
        assert result["remaining_shares"] == "0" and result["filled_proceeds"] == "433.125"
        assert execution.run_simulated_open(disposable_database, OPEN, v3_digest=digest) == result
        for sql in ("UPDATE stocker_sim.fills SET shares = 1", "UPDATE stocker_sim.fills SET proceeds = 1",
                    "UPDATE stocker_sim.positions SET shares = 0.000000001 WHERE security_id = 'SNEX'"):
            with db.transaction(force_rollback=True):
                db.execute(sql)
                with pytest.raises(PlanningRefused):
                    v3_cycle.project(db, raw)
        second = v3_cycle.project(db, raw)
        assert v3_cycle.project(db, raw) == second
        book = wealth_v3.Book.model_validate(second["plan"]["shadow_book"])
        assert not book.holdings and not book.claims and book.cooling[0].age == 0
        assert book.cash == D("212.5") + D("11.25") * 68 * D(".999")
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (D("537.625"),)
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (1,)
