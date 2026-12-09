"""A late worker cannot report the outcome of a reclaimed delivery attempt."""
import inspect
from types import SimpleNamespace

import pytest

from sentinel import alert_service
from sentinel.automation import outbox
from sentinel.automation.model import AutomationRefused, AlertState
from sentinel.feed import store
from tests.sentinel.test_automation_outbox import conn, pg


@pytest.mark.parametrize('result', ['success', 'failure'])
def test_old_attempt_cannot_finish_successor_even_with_same_holder(conn, result):
    outbox.enqueue(conn, idempotency_key='attempt-fence', event_type='TEST',
                   severity='CRITICAL', payload={}, max_attempts=3)
    first = outbox.claim_next(conn, holder_id='same-pid')
    conn.execute("UPDATE sentinel_alert_outbox SET delivery_expires_at=clock_timestamp()-interval '1 second'")
    conn.commit()
    second = outbox.claim_next(conn, holder_id='same-pid')
    assert second.attempt_count == first.attempt_count + 1
    with pytest.raises(AutomationRefused, match='active claim'):
        if result == 'success':
            outbox.mark_delivered(conn, alert_id=first.alert_id, holder_id='same-pid',
                                  attempt=first.attempt_count)
        else:
            outbox.mark_failed(conn, alert_id=first.alert_id, holder_id='same-pid',
                               attempt=first.attempt_count, error='late', retryable=False)
    assert outbox.load_alert(conn, first.alert_id).state is AlertState.DELIVERING
    done = outbox.mark_delivered(conn, alert_id=second.alert_id, holder_id='same-pid',
                                attempt=second.attempt_count)
    assert done.state is AlertState.DELIVERED


class _AfterCommit:
    def __init__(self, connection, callback):
        self._connection = connection
        self._callback = callback

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def commit(self):
        self._connection.commit()
        if self._callback is not None:
            callback, self._callback = self._callback, None
            callback()


def _expire_and_reclaim(writer, alert_id, holder_id):
    writer.execute("UPDATE sentinel_alert_outbox SET delivery_expires_at="
                   " clock_timestamp()-interval '1 second' WHERE alert_id=%s", (alert_id,))
    writer.commit()
    return outbox.claim_next(writer, holder_id=holder_id)


@pytest.mark.parametrize('reload_after_commit', [False, True])
def test_claim_returns_exact_attempt_even_if_reclaimed_after_commit(conn, pg, reload_after_commit):
    alert = outbox.enqueue(conn, idempotency_key='post-commit-race', event_type='TEST',
                           severity='CRITICAL', payload={})
    with store.connect(pg.sync_dsn) as writer:
        reclaimed = []
        paused = _AfterCommit(conn, lambda: reclaimed.append(
            _expire_and_reclaim(writer, alert.alert_id, 'original')))

        def assert_original_identity(claim):
            original = claim(paused, holder_id='original')
            assert reclaimed[0].attempt_count == 2
            assert original.delivery_holder == 'original'
            assert original.attempt_count == 1, 'claimant adopted a successor attempt'

        if reload_after_commit:
            source = inspect.getsource(outbox.claim_next)
            assert source.count('return claimed') == 1
            namespace = dict(vars(outbox))
            exec(compile(source.replace('return claimed', 'return load_alert(conn, alert_id)'),
                         'reloaded-claim-regression', 'exec'), namespace)
            with pytest.raises(AssertionError, match='claimant adopted'):
                assert_original_identity(namespace['claim_next'])
        else:
            assert_original_identity(outbox.claim_next)


@pytest.mark.parametrize('remove_before_transport_check', [False, True])
@pytest.mark.asyncio
async def test_expired_attempt_stops_before_unfenced_transport(
        conn, pg, monkeypatch, remove_before_transport_check):
    alert = outbox.enqueue(conn, idempotency_key='before-transport-race', event_type='TEST',
                           severity='CRITICAL', payload={})
    calls = []
    adapter = SimpleNamespace(deliver=lambda _alert, key: calls.append(key))
    with store.connect(pg.sync_dsn) as writer:
        paused = _AfterCommit(conn, lambda: _expire_and_reclaim(
            writer, alert.alert_id, 'successor'))
        if remove_before_transport_check:
            monkeypatch.setattr(outbox, '_require_live_attempt', lambda *_args, **_kwargs: None)
        with pytest.raises(AutomationRefused, match='active claim'):
            await outbox.dispatch_once(paused, adapter=adapter, holder_id='original')
        assert calls == ([alert.idempotency_key] if remove_before_transport_check else [])
        latest = outbox.load_alert(writer, alert.alert_id)
        assert latest.delivery_holder == 'successor' and latest.attempt_count == 2


@pytest.mark.asyncio
async def test_lost_claim_commit_response_waits_for_recovery_before_transport(conn, pg):
    alert = outbox.enqueue(conn, idempotency_key='lost-claim-response', event_type='TEST',
                           severity='CRITICAL', payload={})
    calls = []
    adapter = SimpleNamespace(deliver=lambda _alert, key: calls.append(key))

    def lose_response():
        raise ConnectionError('claim commit response lost')

    with pytest.raises(ConnectionError, match='claim commit response lost'):
        await outbox.dispatch_once(_AfterCommit(conn, lose_response),
                                   adapter=adapter, holder_id='original')
    assert not calls
    with store.connect(pg.sync_dsn) as writer:
        assert outbox.load_alert(writer, alert.alert_id).state is AlertState.DELIVERING
        assert not (await outbox.dispatch_once(writer, adapter=adapter, holder_id='replacement')).alert
        writer.execute("UPDATE sentinel_alert_outbox SET delivery_expires_at="
                       " clock_timestamp()-interval '1 second' WHERE alert_id=%s", (alert.alert_id,))
        writer.commit()
        delivery = await outbox.dispatch_once(writer, adapter=adapter, holder_id='replacement')
        assert delivery.alert.attempt_count == 2
        assert delivery.alert.state is AlertState.DELIVERED
    assert calls == [alert.idempotency_key]


def test_health_incident_survives_leader_replacement(conn):
    health = SimpleNamespace(policy_state='SCHEDULER_STALLED', control_generation=1,
                             latest_cycle_id=None, latest_cycle_state=None,
                             broker_outcome_unresolved=False, leader_holder='host-a')
    first = alert_service._enqueue_health_incident(conn, health=health, max_attempts=3)
    health.leader_holder = 'host-b'
    second = alert_service._enqueue_health_incident(conn, health=health, max_attempts=3)
    assert first.alert_id == second.alert_id

__all__ = ['conn', 'pg']
