"""Replay, crash recovery and refusal at the private PostgreSQL boundary."""

from dataclasses import replace
from hashlib import sha256

import psycopg
import pytest

from stocker_batch import testudo, testudo_daily as daily
from test_testudo import epoch_panel


@pytest.fixture
def frames(monkeypatch):
    it = testudo.sessions(epoch_panel(monkeypatch))
    return [next(it) for _ in range(4)]


def snapshot(frame):
    c = frame.close
    return daily.Snapshot(portfolio=frame.portfolio, signals=c.state, peak=c.peak, decision=c.decision)


def tape(frame):
    c = frame.close
    return daily.Tape(market=c.market, window=c.measurements).model_dump_json().encode()


def initialize(conn, frame):
    raw = snapshot(frame).model_dump_json().encode()
    return daily.initialize(conn, raw, approved_sha256=sha256(raw).hexdigest())


def test_restart_and_catch_up_from_committed_prefix(frames, disposable_database):
    start, first, second, last = frames
    with psycopg.connect(disposable_database) as db:
        origin = initialize(db, start).key
        with pytest.raises(ValueError, match="duplicate"):
            daily.append(db, b'{"market":{},' + tape(first)[1:], origin=origin, predecessor=origin)
        one = daily.append(db, tape(first), origin=origin, predecessor=origin)
        assert one.state == snapshot(first)
        assert daily.append(db, tape(first), origin=origin, predecessor=origin) == one
        with pytest.raises(ValueError, match="conflicting"):
            daily.append(db, tape(first) + b" ", origin=origin, predecessor=origin)
        with pytest.raises(ValueError, match="stale"):
            daily.append(db, tape(second), origin=origin, predecessor=origin)
        with pytest.raises(ValueError):
            daily.append(db, tape(last), origin=origin, predecessor=one.key)
        with pytest.raises(RuntimeError):
            with db.transaction():
                daily.append(db, tape(second), origin=origin, predecessor=one.key)
                raise RuntimeError("lost worker")
    with psycopg.connect(disposable_database) as db:
        saved = daily.resume(db, origin=origin)
        assert saved == one
        for frame in [second, last]:
            saved = daily.append(db, tape(frame), origin=origin, predecessor=saved.key)
            assert saved.state == snapshot(frame)
        assert daily.resume(db, origin=origin) == saved


def test_anchor_payload_and_older_evidence_are_checked(frames, disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        with pytest.raises(ValueError, match="starting state"):
            daily.initialize(db, b"{}", approved_sha256="0" * 64)
        first = initialize(db, frames[0])
        one = daily.append(db, tape(frames[1]), origin=first.key, predecessor=first.key)
        daily.append(db, tape(frames[2]), origin=first.key, predecessor=one.key)
        with pytest.raises(ValueError, match="broken"):
            daily.resume(db, origin=one.key)
        db.execute("UPDATE testudo_research.closes SET inputs = %s WHERE key = %s", (b"changed", one.key))
        with pytest.raises(ValueError, match="broken"):
            daily.resume(db, origin=first.key)


def test_blocks_deployment_database(frames, disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        db.execute("CREATE SCHEMA stocker_rebuild")
        with pytest.raises(ValueError, match="separate"):
            initialize(db, frames[0])
        assert db.execute("SELECT to_regnamespace('testudo_research')").fetchone() == (None,)


def test_reject_mixed_measurements_and_missing_peers(frames):
    current = snapshot(frames[1])
    assert current.portfolio.book.holdings
    extra = current.signals.prices | {"unexpected": 1.}
    for update in (dict(peers={}), dict(navs=(1.,)), dict(prices={}), dict(prices=extra)):
        bad = current.model_copy(update={"signals": current.signals.model_copy(update=update)})
        with pytest.raises(ValueError, match="inconsistent"):
            daily.Snapshot.model_validate_json(bad.model_dump_json())
    mixed = current.model_copy(update={"decision": frames[0].close.decision})
    with pytest.raises(ValueError, match="inconsistent"):
        daily.Snapshot.model_validate_json(mixed.model_dump_json())
    for update in (dict(healthy_leadership=9), dict(owned_streak=5), dict(damage_history=(1.1, 0.))):
        ck = replace(current.decision.checkpoint, **update)
        with pytest.raises(ValueError, match="inconsistent"):
            daily.Snapshot(portfolio=current.portfolio, signals=current.signals, peak=current.peak,
                           decision=replace(current.decision, checkpoint=ck))


def test_reject_artificial_missed_fill(frames):
    close = daily.Tape.model_validate_json(tape(frames[1]))
    bad = close.market.model_copy(update={"miss": daily.wealth_v3.Miss(security_id="example")})
    with pytest.raises(ValueError, match="simulated missed"):
        daily.advance(snapshot(frames[0]), daily.Tape(market=bad, window=close.window))
