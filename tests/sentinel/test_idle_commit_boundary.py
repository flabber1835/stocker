"""Commit uncertainty stays explicit and never splits review from publication."""
from dataclasses import replace
from datetime import datetime
import inspect
import textwrap

import psycopg
import pytest

from sentinel.panel import composition, model, projection_service as producer
from tests.sentinel.test_operational_projection_service import operational, conn, pg, publish, state  # noqa: F401


@pytest.mark.parametrize('committed', [False, True])
def test_publication_commit_transport_loss_is_atomic_and_never_replayed(operational, monkeypatch, committed):
    from sentinel.feed import store

    connection, owner, condition = operational
    instance = 'private-uncertain-commit'
    publish(operational, instance=instance)
    before = state(connection)
    signature = connection.execute("SELECT signature FROM sentinel_operational_verification_receipts "
                                   "WHERE scope='DASHBOARD'").fetchone()
    connection.rollback()
    condition['broker'] = model.FAIL
    composition.collect(connection.info.dsn, owner, '/private', instance)
    connect, calls = store.connect, []

    class CommitTransport:
        def __init__(self, actual):
            self.actual = actual

        def __getattr__(self, name):
            return getattr(self.actual, name)

        def commit(self):
            calls.append(committed)
            if committed:
                self.actual.commit()
            raise psycopg.OperationalError('private commit confirmation lost')

    monkeypatch.setattr(store, 'connect', lambda *args, **kwargs: CommitTransport(connect(*args, **kwargs)))
    with pytest.raises(psycopg.OperationalError, match='confirmation lost'):
        producer.publish_once(connection.info.dsn, owner, '/private', instance)
    assert calls == [committed], 'uncertain commit was replayed'
    after = state(connection)
    current_signature = connection.execute("SELECT signature FROM sentinel_operational_verification_receipts "
                                          "WHERE scope='DASHBOARD'").fetchone()
    connection.rollback()
    if committed:
        assert after['head'] > before['head'] and current_signature != signature
    else:
        assert after == before and current_signature == signature
    current = producer.read(connection.info.dsn)
    assert current.operator_review.head == after['head']
    assert current.row('broker').status == (model.FAIL if committed else model.OK)


@pytest.mark.parametrize('alignment', ['SCHEDULED', 'SCHEDULED_WITH_HISTORY'])
def test_actual_scheduled_rows_without_asof_rebind_with_original_clocks(
        operational, monkeypatch, alignment):
    from tests.sentinel import test_idle_scheduled_observation as scheduled
    make = scheduled.scheduled_row
    monkeypatch.setattr(scheduled, 'scheduled_row', lambda *args, **kwargs:
                        replace(make(*args, **kwargs), as_of=None))
    scheduled.test_scheduled_valuation_rebind_preserves_warning_and_original_clocks(operational, alignment)


def test_ack_during_collection_survives_the_fresh_publication_fence(operational, monkeypatch):
    from sentinel.panel import readiness_handoff, review

    connection, owner, _ = operational
    instance = 'private-ack-during-collection'
    publish(operational, instance=instance)
    original = producer.read(connection.info.dsn)
    accepted = []

    def acknowledge(*_args, **_kwargs):
        accepted.append(review.Recorder().acknowledge(original, connection.info.dsn,
            original.operator_review.token, actor='private qualifier',
            snapshot_guard=lambda c, p: producer.guard_acknowledgement(c, p, connection.info.dsn)))

    monkeypatch.setattr(readiness_handoff, 'capture', acknowledge)
    result = producer.collect_result(connection.info.dsn, owner, '/private', instance)
    assert result['outcome'] == 'PUBLISHED' and len(accepted) == 1
    current = producer.read(connection.info.dsn)
    assert current.operator_review.head == accepted[0].head
    assert current.operator_review.status == 'CLEAN'


def test_renewed_owner_never_extends_the_candidates_original_owner_expiry(operational, monkeypatch):
    from sentinel.panel import readiness_handoff

    connection, owner, _ = operational
    instance = 'private-original-owner-clock'
    publish(operational, instance=instance)
    # The FULL generation retains its own owner bound. Shorten the owner
    # only for the fast candidate so this exercises the fast receipt cap.
    composition.collect(connection.info.dsn, owner, '/private', instance)
    original_expiry = connection.execute('UPDATE sentinel_operational_verification_owner '
        "SET expires_at=clock_timestamp()+interval '8 seconds' WHERE id=1 RETURNING expires_at").fetchone()[0]
    connection.commit()

    def renew(*_args, **_kwargs):
        connection.execute('UPDATE sentinel_operational_verification_owner '
            "SET expires_at=clock_timestamp()+interval '610 seconds' WHERE id=1")
        connection.commit()

    monkeypatch.setattr(readiness_handoff, 'capture', renew)
    result = producer.publish_once(connection.info.dsn, owner, '/private', instance)
    assert datetime.fromisoformat(result['valid_until']) <= original_expiry


def test_original_owner_clock_has_executed_falsifier(operational, monkeypatch):
    code = textwrap.dedent(inspect.getsource(producer.publish_once))
    guard = 'owner[1], fenced_expiry, stable_expiry'
    assert code.count(guard) == 1
    scope = dict(vars(producer))
    exec(code.replace(guard, 'fenced_expiry, stable_expiry'), scope)
    monkeypatch.setattr(producer, 'publish_once', scope['publish_once'])
    with pytest.raises(AssertionError):
        test_renewed_owner_never_extends_the_candidates_original_owner_expiry(operational, monkeypatch)


@pytest.mark.parametrize(('function', 'entry'), [('_preflight', 'preflight'),
                                               ('_advance_rolling', 'operational_advance')])
def test_redundant_begin_has_executed_falsifier(pg, monkeypatch, function, entry):
    from sentinel import shadow_service
    from tests.sentinel import test_idle_root_fixes as guards

    code = textwrap.dedent(inspect.getsource(shadow_service.committed_read.begin_read_only))
    guard = '"SET TRANSACTION READ ONLY"'
    assert code.count(guard) == 1
    namespace = {}
    exec(code.replace(guard, '"BEGIN TRANSACTION READ ONLY"'), vars(shadow_service.committed_read), namespace)
    monkeypatch.setattr(shadow_service.committed_read, 'begin_read_only', namespace['begin_read_only'])
    with pytest.raises(AssertionError, match='redundant transaction entry'):
        guards.test_shadow_read_entry_is_read_only_without_redundant_begin(pg, monkeypatch, False, entry)
