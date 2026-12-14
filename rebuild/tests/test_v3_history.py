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
