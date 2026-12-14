import psycopg
import pytest

from stocker_batch import execution, v3_cycle
from stocker_batch.planning import PlanningRefused
from test_v3_history import formation, initialize, mark
from v3_cycle_case import OPEN, encode, signals


def test_historical_admission_requires_explicit_opening_actions(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        initialize(db)
        first = v3_cycle.project(db, encode(formation()))
        result = execution.run_simulated_open(disposable_database, OPEN, v3_digest=first["plan_digest"])
        assert result["reason"] == "V3_ACTIONS_MISSING"
        assert not db.execute(f"SELECT 1 FROM {execution.PREFLIGHT}").fetchone()


@pytest.mark.parametrize("kind", ["notice", "cash", "conversion"])
def test_terminal_even_with_quote_cancels_only_affected_entry(disposable_database, kind):
    from stocker_batch import v3_actions, v3_history

    dsn = disposable_database
    with psycopg.connect(dsn, autocommit=True) as db:
        initialize(db)
        data = formation()
        first = v3_cycle.project(db, encode(data))
        names = [e["security_id"] for e in first["plan"]["shadow_book"]["entries"]]
        sid = names[3]
        event = {"notice": v3_actions.TerminalNotice(security_id=sid),
                 "cash": v3_actions.CashDeal(security_id=sid, cash_per_share=50),
                 "conversion": v3_actions.Conversion(security_id=sid, ratio=1, delivered="Z",
                                                     issuer_id="z", source_scale=1)}[kind]
        mark(db, first)
        v3_history.stage(db, first["request_id"], OPEN, (event,))
        db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (50000)")
        db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s,100)", [(n,) for n in names])
        digest = first["plan_digest"]
        result = execution.run_simulated_open(dsn, OPEN, v3_digest=digest)
        assert [o["security_id"] for o in result["orders"]] == [n for n in names if n != sid]
        db.execute("DELETE FROM stocker_sim.opening_actions")
        assert execution.run_simulated_open(dsn, OPEN, v3_digest=digest) == result
        market = dict(session=OPEN.isoformat(), securities=data["market"]["securities"],
                      signals={n: "100" for n in names},
                      quotes={n: dict(raw_open="100", signal_open="100") for n in names})
        close = dict(source="historical", prior_request_id=first["request_id"], prior_digest=digest,
                     market=market, signals=signals(OPEN))
        with pytest.raises(PlanningRefused, match="Confirm every leg"):
            v3_cycle.project(db, encode(close))
        market["events"] = [event.model_dump(mode="json")]
        following = v3_cycle.project(db, encode(close))
        assert sid not in {h["security_id"] for h in following["plan"]["shadow_book"]["holdings"]}
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (19,)


def test_cash_merger_removes_a_settled_holding_before_reentry(disposable_database):
    from stocker_batch import v3_batch, v3_history
    from stocker_batch.v3_actions import CashDeal, TerminalNotice
    from test_v3_allocation import book

    with psycopg.connect(disposable_database, autocommit=True) as db:
        initialize(db)
        old = book()
        plan = dict(source="historical", shadow_nav="1000", target_core_exposure="1",
                    resize_snapshot='{"market":{"securities":{"A":{"raw_close":"100"}}}}')
        db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (0)")
        db.execute("INSERT INTO stocker_sim.positions VALUES ('BIL',10), ('A',1)")
        db.execute("INSERT INTO stocker_sim.quotes VALUES ('BIL',100), ('N',80)")
        event = CashDeal(security_id="A", cash_per_share=100)
        assert v3_history.terminals(old, (TerminalNotice(security_id="A"),)) == []
        terminal = v3_history.terminals(old, (event,))
        assert terminal == ["A"]
        with pytest.raises(PlanningRefused, match="settled"):
            v3_batch._orders(db, "test", old, plan, terminal)
        db.execute("UPDATE stocker_sim.positions SET shares=0 WHERE security_id='A'")
        sell, buy = v3_batch._orders(db, "test", old, plan, terminal)
        assert sell["security_id"] == "BIL" and buy["security_id"] == "N"
        assert buy["budget"] == "50"
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (0,)
        assert old.holdings[0].security_id == "A"
