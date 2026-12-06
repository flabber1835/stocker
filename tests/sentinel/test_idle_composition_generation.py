"""Committed FULL generations order with fast review and snapshot commits."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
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
    path = composition.path(instance)
    full_before = path.read_bytes()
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
            assert path.read_bytes() == full_before
            assert signed_database_state(db) == before
        finally:
            release.set()
        expiry = datetime.fromisoformat(fast.result(timeout=10)['valid_until'])
    assert expiry <= composition.read(owner, instance, now=datetime.now(timezone.utc))[-1]
    assert signed_database_state(db)[1] != before[1]
    composition.failure(dsn, owner, instance, TimeoutError())
    assert path.read_bytes() != full_before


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
def test_full_file_replacement_without_confirmed_commit_uses_only_database_head(
        operational, monkeypatch, committed):
    db, owner, _ = operational
    dsn = db.info.dsn
    instance = 'composition-uncertain-full-commit'
    publish(operational, instance=instance)
    before = signed_database_state(db)
    path = composition.path(instance)
    old_digest = hashlib.sha256(path.read_bytes()).hexdigest()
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

    file_digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert file_digest != old_digest
    assert db.execute(f'SELECT subject_sha256 FROM {snapshots.schema.RECEIPTS} WHERE scope=%s',
                      (composition.HEAD_SCOPE,)).fetchone() == ((file_digest if committed else old_digest),)
    db.rollback()
    result = producer.collect_result(dsn, owner, '/private', instance)
    assert result['outcome'] == ('PUBLISHED' if committed else 'SUPERSEDED')
    assert (signed_database_state(db) != before) is committed
    if not committed:
        composition.collect(dsn, owner, '/private', instance)
        assert producer.collect_result(dsn, owner, '/private', instance)['outcome'] == 'PUBLISHED'


def test_takeover_fences_old_full_and_fast_without_touching_the_new_owner(operational, monkeypatch):
    db, owner, _ = operational
    old_instance = 'composition-old-owner'
    new_instance = 'composition-new-owner'
    dsn = db.info.dsn
    publish(operational, instance=old_instance)
    path = composition.path(old_instance)
    old_material = path.read_bytes()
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
            assert path.read_bytes() == old_material
            composition.collect(dsn, new_owner, '/private', new_instance)
        finally:
            release.set()
        with pytest.raises(producer.CollectionSuperseded, match='owner changed'):
            fast.result(timeout=10)
    assert signed_database_state(db) == before
    producer.publish_once(dsn, new_owner, '/private', new_instance)
    assert signed_database_state(db)[1] != before[1]
