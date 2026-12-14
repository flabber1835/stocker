"""Synthetic Monday with a split, a new dividend claim and a new admission."""

from datetime import date
import json

from stocker_batch import execution, postgres, sentinel_checkpoints as journal, simulator
from sentinel_cases import reading

PRIOR = date(2026, 7, 17)
CLOSE = date(2026, 7, 20)
OPEN = date(2026, 7, 21)


def signals(session):
    return reading(session, recent_r20=-.1, spy_r20=0, damaged_breadth=0,
                   green_breadth=1).model_dump(mode="json", exclude={"shadow_nav", "shadow_drawdown"})


def seed(db, *, prior_leadership=-.1, history=()):
    postgres.initialize(db)
    execution.initialize(db)
    simulator.initialize(db)
    journal.initialize(db)
    parent = None
    for observation in history:
        parent, _ = journal.replay_close(db, observation, previous_id=parent)
    parent, _ = journal.replay_close(
        db, reading(PRIOR, shadow_nav=1000, shadow_drawdown=-.2, recent_r20=prior_leadership, spy_r20=0),
        previous_id=parent,
    )
    return dict(
        source="synthetic", checkpoint_id=parent, prior_peak="1250",
        prior=dict(session=PRIOR.isoformat(), cash="190", initialized=True, formation_started=True,
                   holdings=[dict(slot=0, security_id="SNEX", issuer_id="S", shares="7.5",
                                  entry_signal="80", peak="100", age=3)]),
        market=dict(session=CLOSE.isoformat(), signals={"SNEX": "105"},
                    securities={"SNEX": dict(issuer_id="S", ticker="SNEX", raw_close="70"),
                                "NEW": dict(issuer_id="N", ticker="NEW", raw_close="90",
                                            signals=dict(momentum=1, recent=0, volatility=1, score=5))},
                    events=[dict(kind="split", security_id="SNEX", ratio="1.5"),
                            dict(kind="dividend", security_id="SNEX", source="example", per_share="2")]),
        signals=signals(CLOSE),
    )


def encode(data):
    return json.dumps(data).encode()


def fund(db, cash="104.50"):
    # Model a previously scaled sleeve. The dividend has not posted.
    db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (%s)", (cash,))
    db.execute("INSERT INTO stocker_sim.positions VALUES ('SNEX', 6.1875), ('BIL', 5)")
    db.execute("INSERT INTO stocker_sim.quotes VALUES ('NEW', 80), ('BIL', 90), ('SNEX', 70)")
