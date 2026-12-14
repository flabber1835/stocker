from datetime import date
from uuid import UUID

import psycopg
import pytest

from stocker_batch import v3_shadow, sentinel_checkpoints
from stocker_batch.planning import PlanningRefused
from stocker_batch.sentinel_planning import DatedSignals
from stocker_batch.wealth_v3 import Market
from test_v3_feed import feed
from test_v3_posting import ACCOUNT, Cycle, cycle
from v3_cycle_case import signals


def step(c, source, account=UUID(ACCOUNT)):
    close = Market(session=c.day, securities=c.securities,
                   signals={sid: "100" for sid in c.securities},
                   quotes={sid: dict(raw_open="100", signal_open="100") for sid in c.securities})
    return v3_shadow.replay(c.dsn, source, account, c.result["request_id"], c.result["plan_digest"],
                            c.directory(), close, DatedSignals.model_validate(signals(c.day)))


def test_three_read_only_market_cycles_reuse_openings_without_orders(cycle):
    c = cycle
    source = feed()
    with pytest.raises(PlanningRefused):
        step(c, source, UUID(int=3))
    source._get_json.assert_not_called()
    for session in (date(2026, 7, 22), date(2026, 7, 23), date(2026, 7, 24)):
        assert c.day == session
        result = step(c, source)
        assert result.opening["status"] == "no_trade"
        assert step(c, source) == result
        c.result = result.close
    assert source._get_json.call_count == 3
    assert c.db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
    assert c.db.execute(f"SELECT count(*) FROM {sentinel_checkpoints.TABLE}").fetchone() == (5,)


def test_unknown_opening_cannot_create_close(cycle, monkeypatch):
    c = cycle
    monkeypatch.setattr(v3_shadow.execution, "run_simulated_open", lambda *a, **kw: {"status": "unknown"})
    with pytest.raises(PlanningRefused) as blocked:
        step(c, feed())
    assert blocked.value.reason == "RC1_OPENING_UNRESOLVED"
    assert c.db.execute(f"SELECT count(*) FROM {sentinel_checkpoints.TABLE}").fetchone() == (2,)


def test_formation_rerun_never_repeats_a_fill_or_the_market_read(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        c = Cycle(db, disposable_database)
        source = feed()
        result = step(c, source)
        assert result.opening["status"] == "reconciled"
        assert len(result.opening["orders"]) == 20
        assert step(c, source) == result
        source._get_json.assert_called_once()
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
        assert db.execute("SELECT count(*) FROM stocker_sim.positions WHERE shares=25").fetchone() == (20,)
        assert c.cash() == 0
