"""Research starts before formation with no artificial Sentinel observation."""

import psycopg
import pytest

from stocker_batch import execution, postgres, simulator, sentinel_checkpoints as journal, v3_cycle
from stocker_batch.planning import PlanningRefused
from v3_cycle_case import CLOSE, OPEN, PRIOR, encode, signals
from sentinel_cases import reading


def initialize(db):
    for module in (postgres, execution, simulator, journal):
        module.initialize(db)


def origin():
    return dict(source="historical", checkpoint_id="origin", prior_peak="50000",
                prior=dict(session=PRIOR.isoformat(), cash="50000", formation_started=False, initialized=False),
                market=dict(session=CLOSE.isoformat(), securities={}), signals=signals(CLOSE))


def test_first_close_has_one_observation_and_requires_reconciled_matching_source(disposable_database):
    dsn = disposable_database
    with psycopg.connect(dsn, autocommit=True) as db:
        initialize(db)
        data = origin()
        first = v3_cycle.project(db, encode(data))
        assert v3_cycle.project(db, encode(data)) == first
        assert first["plan"]["target_core_exposure"] == "1"
        assert db.execute(f"SELECT session, previous_id FROM {journal.TABLE}").fetchall() == [(CLOSE, None)]
        next_day = dict(source="historical", prior_request_id=first["request_id"], prior_digest=first["plan_digest"],
                        market=dict(session=OPEN.isoformat(), securities={}), signals=signals(OPEN))
        with pytest.raises(PlanningRefused, match="quiet"):
            v3_cycle.project(db, encode(next_day))
        assert execution.run_simulated_open(dsn, OPEN, v3_digest=first["plan_digest"])["status"] == "no_trade"
        with pytest.raises(PlanningRefused, match="source"):
            v3_cycle.project(db, encode(next_day | {"source": "synthetic"}))
        second = v3_cycle.project(db, encode(next_day))
        assert second["plan"]["source"] == "historical"
        assert db.execute(f"SELECT previous_id FROM {journal.TABLE} WHERE session = %s", (OPEN,)).fetchone() == (
            first["plan"]["sentinel_checkpoint_id"],)


def test_origin_cannot_reset_ownership_peak_or_history(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        initialize(db)
        data = origin()
        for change in (dict(source="synthetic"), dict(prior_peak="55000"), dict(checkpoint_id="a" * 64),
                       dict(prior=data["prior"] | dict(formation_started=True, initialized=True))):
            with pytest.raises(ValueError):
                v3_cycle.project(db, encode(data | change))
        journal.replay_close(db, reading(PRIOR), previous_id=None)
        with pytest.raises(PlanningRefused, match="empty Sentinel"):
            v3_cycle.project(db, encode(data))
        assert db.execute(f"SELECT count(*) FROM {postgres.TABLE}").fetchone() == (0,)


def test_historical_formation_preserves_cash_dust_and_recovers_once(disposable_database, monkeypatch):
    from decimal import Decimal as D
    from unittest.mock import Mock

    from cli_helpers import crash_morning

    with psycopg.connect(disposable_database, autocommit=True) as db:
        initialize(db)
        data = origin()
        data["market"]["securities"] = {
            f"N{i:02d}": dict(issuer_id=str(i), ticker=f"N{i:02d}", raw_close="100",
                              signals=dict(momentum=1, recent=0, volatility=1, score=i)) for i in range(25)
        }
        first = v3_cycle.project(db, encode(data))
        digest = first["plan_digest"]
        db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (50000)")
        names = [e["security_id"] for e in first["plan"]["shadow_book"]["entries"]]
        assert len(names) == 20
        db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s,97)", [(n,) for n in names[:-1]])
        assert execution.run_simulated_open(disposable_database, OPEN, v3_digest=digest)["reason"] == "V3_PRICE_MISSING"
        assert db.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (0,)
        db.execute("INSERT INTO stocker_sim.quotes VALUES (%s,97)", (names[-1],))
        crash_morning(disposable_database, OPEN, "buy_by_notional", v3_digest=digest)
        submit = Mock(wraps=execution.buy_by_notional)
        monkeypatch.setattr(execution, "buy_by_notional", submit)
        result = execution.run_simulated_open(disposable_database, OPEN, v3_digest=digest)
        assert result["status"] == "reconciled"
        qty = D("25.773195876")
        cost = qty * 97
        assert cost < 2500 < cost + D("0.000000097")
        for order in result["orders"]:
            assert order["budget"] == "2500" and D(order["filled_notional"]) == cost
            assert D(order["filled_shares"]) == qty
        db.execute("UPDATE stocker_sim.quotes SET price = 100")
        assert execution.run_simulated_open(disposable_database, OPEN, v3_digest=digest) == result
        assert submit.call_count == 19
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (50000 - cost * 20,)
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
