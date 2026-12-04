"""Real two-connection races at the coherent read/commit boundary."""
from datetime import datetime, timezone
import inspect
import textwrap

import psycopg
import pytest

from sentinel.panel import composition, model, projection_service as producer
from sentinel.panel import readiness_handoff, review_store
from tests.sentinel.test_operational_projection_service import (
    operational, conn, pg, publish, save_financial, state,  # noqa: F401
)


class ObservedConnection:
    def __init__(self, connection, serialization_errors):
        self.connection = connection
        self.serialization_errors = serialization_errors

    def execute(self, sql, *args, **kwargs):
        try:
            return self.connection.execute(sql, *args, **kwargs)
        except psycopg.errors.SerializationFailure:
            self.serialization_errors.append(str(sql))
            raise

    def __getattr__(self, name):
        return getattr(self.connection, name)


@pytest.mark.parametrize('mutation', ['owner_renewal', 'owner_replacement', 'owner_expiry', 'negative_receipt',
                                     'diagnostic_insert', 'diagnostic_update', 'native_change'])
def test_fresh_publication_fence_never_locks_the_old_snapshot(operational, monkeypatch, mutation):
    from sentinel.feed import store
    from sentinel.panel import attempt_store, operational_schema
    from tests.sentinel.test_observer_attempt_store import attempt

    connection, owner, condition = operational
    condition['financial'] = True
    save_financial(connection, 'SHADOW')
    save_financial(connection, 'PAPER')

    def write_diagnostic(index):
        value = attempt(index=index, outcome='RUNNING')
        value['completed_at'] = None
        attempt_store.publish_owned(connection, owner_id=owner, scope='PAPER', attempt=value,
                                    now=review_store.database_now(connection))
        connection.commit()

    if mutation == 'diagnostic_update':
        write_diagnostic(1)
    instance = 'private-fresh-fence-'+mutation
    before_result = publish(operational, instance=instance)
    before = state(connection)
    serializations = []
    connect = store.connect
    monkeypatch.setattr(store, 'connect', lambda *args, **kwargs:
                        ObservedConnection(connect(*args, **kwargs), serializations))
    calls = []

    def mutate(*_args, **_kwargs):
        connection.execute("SET LOCAL lock_timeout='250ms'")
        if mutation == 'owner_renewal':
            connection.execute(f'UPDATE {operational_schema.OWNER} '
                "SET expires_at=clock_timestamp()+interval '610 seconds' WHERE owner_id=%s", (owner,))
        elif mutation == 'owner_replacement':
            connection.execute(f'UPDATE {operational_schema.OWNER} '
                "SET owner_id='00000000-0000-0000-0000-000000000099' WHERE owner_id=%s", (owner,))
        elif mutation == 'owner_expiry':
            connection.execute(f'UPDATE {operational_schema.OWNER} '
                "SET expires_at=clock_timestamp()-interval '1 second' WHERE owner_id=%s", (owner,))
        elif mutation == 'negative_receipt':
            save_financial(connection, 'PAPER', [model.paper_reconciliation_row(state='MISMATCH')])
        elif mutation.startswith('diagnostic_'):
            write_diagnostic(2)
        else:
            connection.execute('UPDATE sentinel_automation_control SET generation=generation+1 WHERE id=1')
        connection.commit()
        calls.append(mutation)

    monkeypatch.setattr(readiness_handoff, 'capture', mutate)
    result = producer.collect_result(connection.info.dsn, owner, '/private', instance)
    assert calls == [mutation]
    assert serializations == [], 'late row locks still used an obsolete snapshot'
    if mutation == 'owner_renewal':
        assert result['outcome'] == 'PUBLISHED'
        assert datetime.fromisoformat(result['valid_until']) <= datetime.fromisoformat(before_result['valid_until'])
        assert state(connection)['head'] == before['head']
    else:
        assert result == {'outcome':'SUPERSEDED'}
        assert state(connection) == before, 'changed inputs recorded a review from the old view'


def test_diagnostic_version_fence_has_executed_falsifier(operational, monkeypatch):
    code = textwrap.dedent(inspect.getsource(producer._publication_fence))
    guard = '_receipt_versions(conn, include_attempts=include_attempts) != receipt_versions'
    assert code.count(guard) == 1
    scope = dict(vars(producer))
    exec(code.replace(guard, 'False'), scope)
    monkeypatch.setattr(producer, '_publication_fence', scope['_publication_fence'])
    with pytest.raises(AssertionError):
        test_fresh_publication_fence_never_locks_the_old_snapshot(
            operational, monkeypatch, 'diagnostic_insert')


def test_native_subject_fence_has_executed_falsifier(operational, monkeypatch):
    code = textwrap.dedent(inspect.getsource(producer._publication_fence))
    guard = 'display_dependencies.combined_subjects(basis) != subjects'
    assert code.count(guard) == 1
    scope = dict(vars(producer))
    exec(code.replace(guard, 'False'), scope)
    monkeypatch.setattr(producer, '_publication_fence', scope['_publication_fence'])
    with pytest.raises(AssertionError):
        test_fresh_publication_fence_never_locks_the_old_snapshot(
            operational, monkeypatch, 'native_change')


def test_fresh_fence_keeps_one_snapshot_without_blocking_native_writes(operational, monkeypatch):
    from sentinel.panel import display_dependencies, operational_snapshot as snapshots

    writer, owner, _ = operational
    dsn = writer.info.dsn
    with psycopg.connect(dsn) as reader:
        reader.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        context = snapshots.context(reader, dsn)
        subjects = snapshots.subjects(reader, dsn)
        versions = producer._receipt_versions(reader, include_attempts=True)
        capture = display_dependencies.capture
        calls = []

        def concurrent_capture(connection, *args, **kwargs):
            before = connection.execute('SELECT generation FROM sentinel_automation_control WHERE id=1').fetchone()
            writer.execute("SET LOCAL lock_timeout='250ms'")
            writer.execute('UPDATE sentinel_automation_control SET generation=generation+1 WHERE id=1')
            writer.commit()
            after = connection.execute('SELECT generation FROM sentinel_automation_control WHERE id=1').fetchone()
            assert after == before, 'write fence mixed snapshots across a native commit'
            calls.append(before)
            return capture(connection, *args, **kwargs)

        monkeypatch.setattr(display_dependencies, 'capture', concurrent_capture)
        assert producer._publication_fence(reader, dsn, owner, context=context, subjects=subjects,
            receipt_versions=versions, include_attempts=True) is not None
        assert len(calls) == 1
        reader.rollback()
        assert reader.execute('SELECT generation FROM sentinel_automation_control WHERE id=1').fetchone()[0] == calls[0][0]+1


def test_fresh_fence_snapshot_has_executed_falsifier(operational, monkeypatch):
    code = textwrap.dedent(inspect.getsource(producer._publication_fence))
    guard = 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ'
    assert code.count(guard) == 1
    scope = dict(vars(producer))
    exec(code.replace(guard, 'SET TRANSACTION ISOLATION LEVEL READ COMMITTED'), scope)
    monkeypatch.setattr(producer, '_publication_fence', scope['_publication_fence'])
    with pytest.raises(AssertionError, match='mixed snapshots'):
        test_fresh_fence_keeps_one_snapshot_without_blocking_native_writes(operational, monkeypatch)
