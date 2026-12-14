from decimal import Decimal as D
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import execution, v3_cycle, wealth_v3
from stocker_batch.planning import PlanningRefused
from cli_helpers import crash_morning
from v3_cycle_case import OPEN, encode, fund, seed, signals


def mixed(db):
    data = seed(db)
    data["market"]["signals"]["SNEX"] = "60"
    first = v3_cycle.project(db, encode(data))
    fund(db, "1")
    market = dict(session=OPEN.isoformat(), signals={"NEW": "90"}, securities=data["market"]["securities"],
                  quotes={"NEW": dict(raw_open="100", signal_open="100"),
                          "SNEX": dict(raw_open="68", signal_open="102")})
    return first["plan_digest"], encode(dict(source="synthetic", prior_request_id=first["request_id"],
                                             prior_digest=first["plan_digest"], market=market, signals=signals(OPEN)))


@pytest.mark.parametrize("crash", ["sell_full_position", "buy_by_notional"])
def test_sale_funds_admission_once_after_crash(disposable_database, monkeypatch, crash):
    dsn = disposable_database
    with psycopg.connect(dsn, autocommit=True) as db:
        digest, raw = mixed(db)
        crash_morning(dsn, OPEN, crash, v3_digest=digest)
        with pytest.raises(PlanningRefused):
            v3_cycle.project(db, raw)
        monkeypatch.setattr(execution, "sell_full_position", Mock(side_effect=AssertionError("duplicate sale")))
        buy = Mock(wraps=execution.buy_by_notional)
        monkeypatch.setattr(execution, "buy_by_notional", buy)
        result = execution.run_simulated_open(dsn, OPEN, v3_digest=digest)
        assert result["status"] == "reconciled"
        sale, entry = result["orders"]
        assert (sale["security_id"], sale["filled_shares"], sale["remaining_shares"]) == ("SNEX", "6.1875", "0")
        assert (entry["security_id"], entry["filled_notional"]) == ("NEW", "27.5")
        assert sale["client_order_id"] != entry["client_order_id"]
        monkeypatch.setattr(execution, "find_outcome", Mock(side_effect=AssertionError("repeat lookup")))
        assert execution.run_simulated_open(dsn, OPEN, v3_digest=digest) == result
        assert buy.call_count == int(crash == "sell_full_position")
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (D("406.625"),)
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (2,)
        for sql in ("UPDATE stocker_sim.positions SET shares = 0.01 WHERE security_id = 'SNEX'",
                    "UPDATE stocker_sim.fills SET shares = 0.1 WHERE security_id = 'NEW'",
                    f"UPDATE {execution.INTENTS} SET result = result - 'filled_proceeds' WHERE security_id = 'SNEX'",
                    f"UPDATE {execution.PREFLIGHT} SET result = result #- '{{orders,1}}'"):
            with db.transaction(force_rollback=True):
                db.execute(sql)
                with pytest.raises(PlanningRefused):
                    v3_cycle.project(db, raw)
        second = v3_cycle.project(db, raw)
        book = wealth_v3.Book.model_validate(second["plan"]["shadow_book"])
        assert [h.security_id for h in book.holdings] == ["NEW"]
        assert book.cooling[0].security_id == "SNEX"


def test_unresolved_first_sale_never_starts_buy(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        digest, raw = mixed(db)
        crash_morning(disposable_database, OPEN, "sell_full_position", v3_digest=digest, commit_outcome=False)
        for _ in range(2):
            assert execution.run_simulated_open(disposable_database, OPEN, v3_digest=digest)["status"] == "unknown"
        assert db.execute(f"SELECT security_id FROM {execution.INTENTS}").fetchall() == [("SNEX",)]
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (0,)
        with pytest.raises(PlanningRefused):
            v3_cycle.project(db, raw)


def test_missing_sale_proceeds_block_the_dependent_buy(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        digest, _ = mixed(db)
        crash_morning(disposable_database, OPEN, "sell_full_position", v3_digest=digest)
        db.execute("UPDATE stocker_sim.fills SET proceeds = NULL")
        result = execution.run_simulated_open(disposable_database, OPEN, v3_digest=digest)
        assert result["status"] != "reconciled"
        assert db.execute(f"SELECT security_id FROM {execution.INTENTS}").fetchall() == [("SNEX",)]


def test_first_formation_funds_all_twenty_slots_once(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        data = seed(db)
        data["prior"].update(initialized=False, formation_started=False, holdings=[], cash="1000")
        names = {f"S{i:02d}": dict(issuer_id=str(i), ticker=f"S{i:02d}", raw_close="100",
                                   signals=dict(momentum=1, recent=0, volatility=1, score=i)) for i in range(25)}
        data["market"] = dict(session=data["market"]["session"], securities=names)
        first = v3_cycle.project(db, encode(data))
        db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (550)")
        db.execute("INSERT INTO stocker_sim.positions VALUES ('BIL', 5)")
        db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s, 80)", [(s,) for s in names])
        result = execution.run_simulated_open(disposable_database, OPEN, v3_digest=first["plan_digest"])
        orders = result["orders"]
        assert len(orders) == len({r["client_order_id"] for r in orders}) == 20
        assert [r["security_id"] for r in orders] == [e["security_id"] for e in first["plan"]["shadow_book"]["entries"]]
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (0,)
        assert execution.run_simulated_open(disposable_database, OPEN, v3_digest=first["plan_digest"]) == result
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
