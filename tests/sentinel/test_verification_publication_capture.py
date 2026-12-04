"""A late worker completion cannot publish mismatched financial/attempt states."""
from contextlib import nullcontext
from datetime import datetime, timezone
from threading import Event
import time

import pytest

from sentinel.panel import attempt_store, authority_reader, model, observer_codec, read_projection
from sentinel.panel import verification_service as verifier
from tests.sentinel.test_operational_projection_service import operational, conn, pg  # noqa: F401


@pytest.mark.parametrize('scope', ['PAPER', 'SHADOW'])
def test_completion_between_captures_stays_pending_then_publishes_negative_coherently(operational, monkeypatch, scope):
    db, owner, _ = operational
    started, release, returned, completed = (Event() for _ in range(4))
    keys = read_projection.PAPER_KEYS if scope == 'PAPER' else read_projection.SHADOW_KEYS
    negative = 'paper_reconciliation' if scope == 'PAPER' else 'shadow_verification'
    def runner(_observe, *_args, **_kwargs):
        started.set()
        assert release.wait(5)
        rows = [model.Row(key, key, 'FAILED' if key == negative else 'CHECKED',
                         model.FAIL if key == negative else model.OK) for key in sorted(keys)]
        result = observer_codec.pack(rows, [], observed_at=datetime.now(timezone.utc))
        returned.set()
        return result
    reader = authority_reader.Reader(runner=runner, completion=completed, expected_keys=keys,
        evidence_reader=read_projection.subject_for, key_factory=lambda _url, _paper, key:key,
        unknown_factory=verifier.paper_unknown if scope == 'PAPER' else None,
        retain_failed_attempt=True)
    reader.read(db.info.dsn, include_paper=scope == 'PAPER')
    worker = reader.pending
    assert started.wait(5)
    original = verifier.snapshot
    captures = []
    def snapshot(*args, **kwargs):
        value = original(*args, **kwargs)
        if not captures:
            release.set()
            assert returned.wait(5)
            # With the guard, background completion cannot publish until the
            # pending financial result and RUNNING diagnostic are both captured.
            completed.wait(.25)
        captures.append(value)
        return value
    monkeypatch.setattr(verifier, 'snapshot', snapshot)
    previous = {}
    try:
        verifier._refresh_readers(db, {scope:reader}, db.info.dsn, owner, previous, Event(),
                                 time.monotonic()+15)
        observed = previous[attempt_store.scope_key(scope)]['outcome']
        assert observed == 'RUNNING', observed
        assert all(row['status'] == model.WARN for row in previous[scope][0]['rows'])
        assert completed.wait(5)
        verifier._refresh_readers(db, {scope:reader}, db.info.dsn, owner, previous, Event(),
                                 time.monotonic()+15)
        assert previous[attempt_store.scope_key(scope)]['outcome'] == 'FAILED'
        rows = {row['key']:row for row in previous[scope][0]['rows']}
        assert rows[negative]['status'] == model.FAIL
        assert reader.failure is not None
    finally:
        release.set()
        if worker is not None:
            worker.join(timeout=5)
            assert not worker.is_alive()


@pytest.mark.parametrize('scope', ['PAPER', 'SHADOW'])
def test_removed_atomic_capture_reproduces_inconsistent_publication(operational, monkeypatch, scope):
    monkeypatch.setattr(authority_reader.Reader, 'publication_state', lambda self:nullcontext())
    with pytest.raises(AssertionError, match='COMPLETED'):
        test_completion_between_captures_stays_pending_then_publishes_negative_coherently(
            operational, monkeypatch, scope)
