"""Committed FULL generations order with fast review and snapshot commits."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import inspect
import textwrap
from threading import Event
import time
import uuid

import psycopg
import pytest

from sentinel.panel import composition, operational_snapshot as snapshots, projection_service as producer
from tests.sentinel.test_operational_projection_service import operational, conn, pg, publish, state  # noqa: F401


def signed_database_state(db):
    recorded = state(db)
    receipt = db.execute("SELECT signature FROM sentinel_operational_verification_receipts "
                         "WHERE scope='DASHBOARD'").fetchone()
    db.rollback()
    return recorded, receipt


def committed_input(db):
    row = composition._head(db, document=True)
    db.rollback()
    return row


def test_parked_composition_waits_for_native_change_or_deadline(operational, monkeypatch):
    db, owner, condition = operational
    monkeypatch.setattr(composition, 'scheduled_wait', lambda _: True)
    calls = []
    condition['collect'] = lambda: calls.append(True)
    worker = producer.CompositionCollector()
    source = (db.info.dsn, owner, '/private', 'parked-change-check')
    try:
        first = worker(*source)
        assert first['watch_parked_changes']
        original = committed_input(db)
        assert original[5] - original[4] > timedelta(seconds=30)
        dashboard = producer.publish_once(*source)
        db_now = datetime.now(timezone.utc)
        assert db_now < datetime.fromisoformat(dashboard['valid_until']) <= db_now+timedelta(seconds=30)
        assert worker(*source) == {'outcome': 'UNCHANGED', 'valid_until': first['valid_until']}
        assert committed_input(db) == original
        assert len(calls) == 1

        db.execute(f'INSERT INTO {snapshots.schema.RECEIPTS} VALUES '
                   "('DIAGNOSTIC:PAPER','private',clock_timestamp(),"
                   "clock_timestamp()+interval '30 seconds','{}','changed')")
        db.commit()
        assert worker(*source)['outcome'] == 'PUBLISHED'
        assert committed_input(db) != original
        assert len(calls) == 2

        worker.parked = replace(worker.parked, expires=datetime.now(timezone.utc)+timedelta(seconds=5))
        assert worker(*source)['outcome'] == 'PUBLISHED'
        assert len(calls) == 3
    finally:
        worker.close()


def test_removing_composition_change_guard_has_a_falsifier(operational, monkeypatch):
    source = textwrap.dedent(inspect.getsource(composition.WakeSample.unchanged))
    guard = ' and self.inputs == later.inputs'
    assert source.count(guard) == 1
    namespace = {}
    exec(source.replace(guard, ''), namespace)
    monkeypatch.setattr(composition.WakeSample, 'unchanged', namespace['unchanged'])
    with pytest.raises(AssertionError, match='PUBLISHED'):
        test_parked_composition_waits_for_native_change_or_deadline(operational, monkeypatch)


def pause_before_publication_fence(monkeypatch):
    original = producer._publication_fence
    sampled, release = Event(), Event()

    def pause(*args, **kwargs):
        sampled.set()
        assert release.wait(10), 'controlled publication never released'
        return original(*args, **kwargs)

    monkeypatch.setattr(producer, '_publication_fence', pause)
    return sampled, release


@pytest.mark.parametrize('outcome', ['FAILED', 'PUBLISHED'])
def test_replacement_committing_first_fences_old_positive_and_review(operational, monkeypatch, outcome):
    db, owner, _ = operational
    instance = 'composition-replacement-first'
    publish(operational, instance=instance)
    before = signed_database_state(db)
    sampled, release = pause_before_publication_fence(monkeypatch)
    dsn = db.info.dsn
    with ThreadPoolExecutor(max_workers=1) as pool:
        fast = pool.submit(producer.publish_once, dsn, owner, '/private', instance)
        try:
            assert sampled.wait(10)
            if outcome == 'FAILED':
                composition.failure(dsn, owner, instance, TimeoutError())
            else:
                composition.collect(dsn, owner, '/private', instance)
        finally:
            release.set()
        with pytest.raises(composition.Pending, match='generation changed'):
            fast.result(timeout=10)
    assert signed_database_state(db) == before
    fresh = producer.collect_result(dsn, owner, '/private', instance)
    assert fresh['outcome'] == 'PUBLISHED'
    assert signed_database_state(db)[1] != before[1]


def test_fast_owner_lock_bounds_full_replacement_until_database_commit(operational, monkeypatch):
    db, owner, _ = operational
    instance = 'composition-fast-first'
    publish(operational, instance=instance)
    full_before = committed_input(db)
    before = signed_database_state(db)
    original = snapshots.publish_owned
    staged, release = Event(), Event()

    def stage(*args, **kwargs):
        original(*args, **kwargs)
        staged.set()
        assert release.wait(10), 'controlled commit never released'

    monkeypatch.setattr(snapshots, 'publish_owned', stage)
    dsn = db.info.dsn
    with ThreadPoolExecutor(max_workers=1) as pool:
        fast = pool.submit(producer.publish_once, dsn, owner, '/private', instance)
        try:
            assert staged.wait(10)
            started = time.monotonic()
            with pytest.raises(composition.Pending, match='generation fence busy'):
                composition.failure(dsn, owner, instance, TimeoutError())
            assert time.monotonic() - started < 2
            assert committed_input(db) == full_before
            assert signed_database_state(db) == before
        finally:
            release.set()
        expiry = datetime.fromisoformat(fast.result(timeout=10)['valid_until'])
    assert expiry <= composition.read(db, owner, instance, now=datetime.now(timezone.utc))[-1]
    assert signed_database_state(db)[1] != before[1]
    composition.failure(dsn, owner, instance, TimeoutError())
    assert committed_input(db) != full_before


def test_positive_replacement_fences_captured_negative(operational, monkeypatch):
    db, owner, _ = operational
    instance = 'composition-negative-in-flight'
    dsn = db.info.dsn
    publish(operational, instance=instance)
    before = signed_database_state(db)
    composition.failure(dsn, owner, instance, TimeoutError())
    sampled, release = pause_before_publication_fence(monkeypatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        fast = pool.submit(producer.collect_result, dsn, owner, '/private', instance)
        try:
            assert sampled.wait(10)
            composition.collect(dsn, owner, '/private', instance)
        finally:
            release.set()
        assert fast.result(timeout=10) == {'outcome':'SUPERSEDED'}
    assert signed_database_state(db) == before


@pytest.mark.parametrize('committed', [False, True])
def test_lost_commit_reply_preserves_exactly_the_committed_input(
        operational, monkeypatch, committed):
    db, owner, _ = operational
    dsn = db.info.dsn
    instance = 'composition-uncertain-full-commit'
    publish(operational, instance=instance)
    before = signed_database_state(db)
    previous_input = committed_input(db)
    original = composition._replacement_fence

    class LostCommitReply:
        def __init__(self, conn):
            self.conn = conn

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def commit(self):
            if committed:
                self.conn.commit()
            raise psycopg.OperationalError('private commit confirmation lost')

    @contextmanager
    def lost_reply(*args):
        with original(*args) as (connection, expiry, now):
            yield LostCommitReply(connection), expiry, now

    with monkeypatch.context() as patches:
        patches.setattr(composition, '_replacement_fence', lost_reply)
        with pytest.raises(psycopg.OperationalError, match='confirmation lost'):
            composition.failure(dsn, owner, instance, TimeoutError())

    current = committed_input(db)
    assert (current != previous_input) is committed
    assert current[-1]['outcome'] == ('FAILED' if committed else 'PUBLISHED')
    result = producer.collect_result(dsn, owner, '/private', instance)
    assert result['outcome'] == 'PUBLISHED'
    assert signed_database_state(db)[1] != before[1]
    page = producer.read(dsn)
    if committed:
        assert page.row('operational_projection').value == 'OBSERVATION UNAVAILABLE'
    else:
        assert page.row('broker') is not None


def test_takeover_fences_old_full_and_fast_without_touching_the_new_owner(operational, monkeypatch):
    db, owner, _ = operational
    old_instance = 'composition-old-owner'
    new_instance = 'composition-new-owner'
    dsn = db.info.dsn
    publish(operational, instance=old_instance)
    old_material = committed_input(db)
    before = signed_database_state(db)
    new_owner = str(uuid.uuid4())
    sampled, release = pause_before_publication_fence(monkeypatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        fast = pool.submit(producer.publish_once, dsn, owner, '/private', old_instance)
        try:
            assert sampled.wait(10)
            db.execute(f'UPDATE {snapshots.schema.OWNER} SET owner_id=%s WHERE id=1', (new_owner,))
            db.commit()
            with pytest.raises(composition.Pending, match='owner changed'):
                composition.failure(dsn, owner, old_instance, TimeoutError())
            assert committed_input(db) == old_material
            composition.collect(dsn, new_owner, '/private', new_instance)
        finally:
            release.set()
        with pytest.raises(producer.CollectionSuperseded, match='owner changed'):
            fast.result(timeout=10)
    assert signed_database_state(db) == before
    producer.publish_once(dsn, new_owner, '/private', new_instance)
    assert signed_database_state(db)[1] != before[1]

def test_full_scheduler_receives_the_original_committed_owner_deadline(operational):
    db, owner, _ = operational
    expires = db.execute(f"UPDATE {snapshots.schema.OWNER} SET expires_at=clock_timestamp() "
                         "+ interval '9 seconds' WHERE id=1 RETURNING expires_at").fetchone()[0]
    db.commit()
    result = composition.collect(db.info.dsn, owner, '/private', 'short-owner')
    assert datetime.fromisoformat(result['valid_until']) == expires
    assert committed_input(db)[5] == expires


def test_native_row_replacement_invalidates_warm_fast_reader(operational):
    db, owner, _ = operational
    instance = 'warm-worker-replacement'
    dsn = db.info.dsn
    publish(operational, instance=instance)
    memo = composition.ReadMemo()
    composition.read(db, owner, instance, now=datetime.now(timezone.utc), memo=memo)
    db.rollback()
    # Keep every signed metadata field unchanged. The database row itself was
    # replaced, so a previously decoded positive document must not survive.
    db.execute(f"UPDATE {snapshots.schema.RECEIPTS} SET envelope=envelope || "
               """'{"outcome":"FAILED"}'::jsonb WHERE scope=%s""", (composition.HEAD_SCOPE,))
    db.commit()
    with pytest.raises(ValueError, match='authentication'):
        composition.read(db, owner, instance, now=datetime.now(timezone.utc), memo=memo)
    db.rollback()
