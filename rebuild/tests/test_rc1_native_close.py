import json
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from stocker_batch import rc1_signals, sentinel_checkpoints, v3_cycle, v3_shadow, wealth_v3
from stocker_batch.planning import PlanningRefused
from stocker_batch.postgres import canonical_json
from test_rc1_signals import inputs
from test_rc1_universe import population
from test_v3_feed import feed
from test_v3_history import initialize, mark
from test_v3_posting import ACCOUNT
from v3_cycle_case import signals, OPEN


def rehearsal(db, dsn, native=True):
    seed, _, start, market, window = inputs()
    initialize(db)
    data = seed.model_dump(mode="json") | {"action_account": ACCOUNT}
    if native:
        data["signals"] = start.model_dump(mode="json")
    first = v3_cycle.project(db, canonical_json(data))
    mark(db, first)
    db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (50000)")
    db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s,100)", [(s,) for s in market.securities])
    from test_v3_feed import listing

    directory = {s: listing(OPEN, ticker=s, issuer_id=market.securities[s].issuer_id,
                            asset_id=UUID(int=int(s[1:]) + 1), cusip=s.zfill(9))
                 for s in first["plan"]["action_tickers"]}
    return (dsn, feed(), UUID(ACCOUNT), first["request_id"], first["plan_digest"], directory, market), window


def test_native_replay_updates_once_after_buys_and_resumes_without_recomputing(disposable_database, monkeypatch):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        args, window = rehearsal(db, disposable_database)
        measure, advance = Mock(wraps=rc1_signals.measure), Mock(wraps=wealth_v3.advance)
        monkeypatch.setattr(rc1_signals, "measure", measure)
        monkeypatch.setattr(wealth_v3, "advance", advance)
        cycle = v3_shadow.replay(*args, window)
        assert v3_shadow.replay(*args, window) == cycle
        measure.assert_called_once()
        advance.assert_called_once()
        assert args[1]._get_json.call_count == 1
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
        state = cycle.close["plan"]["measurement_state"]
        assert len(state["navs"]) == 2 and len(state["peers"]) == 20
        blob, = db.execute(f"SELECT payload FROM {sentinel_checkpoints.TABLE} WHERE session = %s",
                           (OPEN,)).fetchone()
        assert json.loads(bytes(blob))["observation"]["green_breadth"] == 1.


def test_bad_measurement_blocks_checkpoint_and_retry_keeps_the_opening(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        args, window = rehearsal(db, disposable_database)
        with pytest.raises(ValueError, match="held"):
            v3_shadow.replay(*args, window.model_copy(update={"owned": {}}))
        assert db.execute(f"SELECT count(*) FROM {sentinel_checkpoints.TABLE}").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
        assert v3_shadow.replay(*args, window).close["status"] == "projected"
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)


@pytest.mark.parametrize("native", [True, False])
def test_measurement_mode_is_fixed_for_the_chain(disposable_database, native):
    from stocker_batch.sentinel_planning import DatedSignals

    with psycopg.connect(disposable_database, autocommit=True) as db:
        args, window = rehearsal(db, disposable_database, native)
        replacement = DatedSignals.model_validate(signals(OPEN)) if native else window
        with pytest.raises(PlanningRefused, match="measurement mode"):
            v3_shadow.replay(*args, replacement)
        assert db.execute(f"SELECT count(*) FROM {sentinel_checkpoints.TABLE}").fetchone() == (1,)


def test_native_universe_warmup_seeds_the_same_exposure_and_entries(disposable_databases):
    from decimal import Decimal
    from stocker_batch import rc1_universe

    spy, catalog, panel = population()
    plans = []
    for native in (False, True):
        with psycopg.connect(disposable_databases(), autocommit=True) as db:
            initialize(db)
            seed, _ = rc1_universe.warmup(catalog.session, catalog, panel, spy, Decimal(125000), native=native)
            record = v3_cycle.project(db, canonical_json(seed.model_dump(mode="json")))
            plans.append(record["plan"])
    assert len(plans[1].pop("measurement_state")["levels"]) == 41
    assert plans[0] == plans[1]
