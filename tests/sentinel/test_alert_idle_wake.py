"""Quiet dispatch uses committed work and leaves canonical incident reads intact."""
import inspect
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from sentinel import alert_service, alert_wake, operational_ddl_epoch
from sentinel.automation import outbox
from sentinel.automation.health import AutomationHealth
from sentinel.execution import evidence_schema
from sentinel.feed import store
from tests.sentinel.test_automation_outbox import conn, pg


@pytest.fixture
def installed_wake_schema(conn):
    operational_ddl_epoch.install(conn)
    evidence_schema.install(conn)
    conn.commit()
    return conn


def test_pending_and_expired_claim_wake_from_committed_rows(installed_wake_schema, pg):
    producer = installed_wake_schema
    with store.connect(pg.sync_dsn) as sender:
        assert not alert_wake.sample(sender, cycle_id=None).delivery_due
        with producer.cursor() as cur:
            outbox._insert_pending_alert(cur, idempotency_key='idle-wakeup',
                event_type='TEST', severity='CRITICAL', payload_json='{}')
        assert not alert_wake.sample(sender, cycle_id=None).delivery_due
        producer.commit()
        assert alert_wake.sample(sender, cycle_id=None).delivery_due
        claim = outbox.claim_next(producer, holder_id='worker', claim_seconds=60)
        producer.rollback()
        assert not alert_wake.sample(sender, cycle_id=None).delivery_due
        producer.execute("UPDATE sentinel_alert_outbox SET delivery_expires_at="
                         " clock_timestamp()-interval '1 second' WHERE alert_id=%s",
                         (claim.alert_id,))
        producer.commit()
        assert alert_wake.sample(sender, cycle_id=None).delivery_due


def test_postgres_scheduler_and_revision_wake_quiet_observer(installed_wake_schema, pg):
    writer = installed_wake_schema
    writer.execute("UPDATE sentinel_automation_control SET enabled=TRUE,"
                   " kill_switch_engaged=FALSE,authority_verdict='PASS',"
                   " deployment_id='local',broker='paper',broker_account_id='local',"
                   " takeover_epoch=1,certificate_sha256=repeat('a',64),"
                   " rollout_mode='LOCAL',rollout_version=1,config_sha256=repeat('b',64)")
    writer.execute("UPDATE sentinel_automation_lease SET holder_id='worker',fence_token=2,"
                   " control_generation=1,acquired_at=clock_timestamp(),"
                   " heartbeat_at=clock_timestamp(),expires_at=clock_timestamp()+interval '1 minute'")
    writer.execute("INSERT INTO sentinel_automation_service_instances(instance_id,state)"
                   " VALUES('worker','WAITING')")
    # This tests the *wake* witness. Signed coverage is authenticated by the
    # canonical observer before the worker can admit a quiet interval.
    writer.execute("INSERT INTO sentinel_execution_evidence_coverage(domain,payload,hmac_sha256)"
                   " VALUES('OBSERVATION','{}',repeat('c',64))")
    writer.commit()
    with store.connect(pg.sync_dsn) as reader:
        before = alert_wake.sample(reader, cycle_id=None)
        assert before.quiet and before.key
        assert not alert_wake.sample(reader, cycle_id='missing-cycle').quiet
        writer.execute("UPDATE sentinel_automation_service_instances SET state='EXECUTE_CALLBACK'"
                       " WHERE instance_id='worker'")
        writer.commit()
        assert not alert_wake.sample(reader, cycle_id=None).quiet
        writer.execute("UPDATE sentinel_automation_service_instances SET state='WAITING'"
                       " WHERE instance_id='worker'")
        writer.execute("UPDATE sentinel_automation_control SET authority_detail='changed'")
        writer.commit()
        changed = alert_wake.sample(reader, cycle_id=None)
        assert changed.quiet and changed.key != before.key
        writer.execute("UPDATE sentinel_automation_lease SET expires_at="
                       " clock_timestamp()-interval '1 second'")
        writer.commit()
        assert not alert_wake.sample(reader, cycle_id=None).quiet


def _ready(now, **changes):
    return AutomationHealth(
        healthy=True, installed=True, operational_ready=True, policy_state='LEADER_ACTIVE',
        control_generation=1, leader_holder='worker', fencing_token=2,
        database_now=now, authority_expires_at=now+timedelta(minutes=1),
    ).model_copy(update=changes)


def _pulse(now, **changes):
    return replace(alert_wake.Pulse(now, False, 1, 'worker', 2, None, True, ('stable',)),
                   **changes)


def test_unknown_and_different_heads_do_not_admit_quiet_observation():
    now = datetime.now(timezone.utc)
    pulse = _pulse(now)
    for before, after, health in [
        (None, pulse, _ready(now)),
        (pulse, _pulse(now, key=('new',)), _ready(now)),
        (pulse, _pulse(now, holder='new'), _ready(now)),
        (pulse, pulse, _ready(now, broker_outcome_unresolved=1)),
        (pulse, pulse, _ready(now, policy_state='SCHEDULER_STALLED')),
    ]:
        assert alert_wake.quiet_observation(before, after, health=health,
                                             started_at=0, poll=2) is None


def _assert_quiet_guard(still_quiet, *, fault):
    now = datetime.now(timezone.utc)
    pulse = _pulse(now)
    quiet = alert_wake.quiet_observation(pulse, pulse,
        health=_ready(now, authority_expires_at=now+timedelta(seconds=5)),
        started_at=0, poll=2)
    assert quiet is not None and still_quiet(quiet, pulse, now=2)
    candidates = {
        'revision': (_pulse(now, key=('changed',)), 2),
        'lease': (_pulse(now, quiet=False), 2),
        'clock': (_pulse(now-timedelta(seconds=1)), 2),
        'authority': (_pulse(now+timedelta(seconds=5)), 5),
        'timer': (pulse, 8),
        'connection': (None, 2),
    }
    sample, tick = candidates[fault]
    assert not still_quiet(quiet, sample, now=tick)


@pytest.mark.parametrize('fault', ['revision','lease','clock','authority','timer','connection'])
def test_quiet_observation_expires_or_revalidates(fault):
    _assert_quiet_guard(alert_wake.QuietObservation.still_quiet, fault=fault)


def test_missing_revision_guard_has_a_behavioral_falsifier():
    import textwrap

    source = textwrap.dedent(inspect.getsource(alert_wake.QuietObservation.still_quiet))
    guard = ' and pulse.key == self.key'
    assert guard in source
    altered = dict(vars(alert_wake))
    exec(compile(source.replace(guard, ''), 'removed-alert-revision-guard', 'exec'), altered)
    with pytest.raises(AssertionError):
        _assert_quiet_guard(altered['still_quiet'], fault='revision')


@pytest.mark.asyncio
async def test_dispatcher_wakes_for_a_committed_alert_without_rebuilding_quiet_health(monkeypatch):
    db_now = datetime.now(timezone.utc)
    ticks = [0.0]
    connects = []
    observed = []
    claims = []
    sleeps = []
    outbox_due = [False]

    class Connection:
        def rollback(self):
            pass

        def close(self):
            pass

    def connect(*_args, **_kwargs):
        conn = Connection()
        connects.append(conn)
        return conn

    def health(conn, **_kwargs):
        observed.append(conn)
        return _ready(db_now)

    async def claim(conn, **_kwargs):
        claims.append(conn)
        outbox_due[0] = False
        return SimpleNamespace(alert=None, error=None, newly_delivered=False)

    async def sleep(stop, seconds):
        sleeps.append(seconds)
        ticks[0] += seconds
        if len(sleeps) == 1:
            outbox_due[0] = True
        elif ticks[0] >= 10:
            stop.set()

    # The SQL test above covers committed-row semantics. This loop trace
    # supplies deterministic wake samples and clocks for retry/cadence checks.
    monkeypatch.setattr(alert_wake, 'sample', lambda *_args, **_kwargs:
                        _pulse(db_now, delivery_due=outbox_due[0]))
    monkeypatch.setattr(alert_wake, 'delivery_due', lambda *_: outbox_due[0])
    monkeypatch.setattr(alert_service, 'time', SimpleNamespace(
        monotonic=lambda: ticks[0], time=time.time))
    monkeypatch.setattr(alert_service.SentinelConfig, 'from_env',
                        lambda: SimpleNamespace(database_url='qualified-isolation'))
    monkeypatch.setattr(alert_service, 'config_from_env', lambda: SimpleNamespace(
        alert_max_attempts=8, alert_claim_seconds=30,
        retry_base_seconds=1, retry_max_seconds=60))
    monkeypatch.setattr(alert_service, 'WebhookAlertAdapter', lambda *_args, **_kwargs:
                        SimpleNamespace(deliver_dispatcher_probe=lambda *_args: None))
    monkeypatch.setattr(alert_service.feed_store, 'connect', connect)
    monkeypatch.setattr(alert_service, 'read_health', health)
    monkeypatch.setattr(alert_service, '_observe_health', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(alert_service, '_sleep_or_stop', sleep)
    monkeypatch.setattr(outbox, 'dispatch_once', claim)
    monkeypatch.setattr(outbox.NotificationHistoryRepair, 'run_if_due', lambda *_: None)
    for method in ('register','heartbeat','record_success'):
        monkeypatch.setattr(alert_service.alert_health, method, lambda *_args, **_kwargs: None)
    monkeypatch.setattr('sentinel.notification_policy.acknowledge_removed_tests', lambda *_: None)
    for key in ('ALPACA_API_KEY','ALPACA_SECRET_KEY','SENTINEL_ALERT_PROGRESS_FD',
                'SENTINEL_WEB_PUSH_VAPID_PRIVATE_KEY','SENTINEL_WEB_PUSH_VAPID_PUBLIC_KEY',
                'SENTINEL_WEB_PUSH_VAPID_SUBJECT'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('SENTINEL_AUTOMATION_ALERT_WEBHOOK_URL', 'https://alerts.example.test/wake')
    monkeypatch.setenv('SENTINEL_AUTOMATION_ALERT_POLL_SECONDS', '2')

    assert await alert_service.run() == 0
    assert len(connects) == 1
    assert observed == connects*2  # startup and the original eight-second check
    assert claims == connects     # only the newly committed outbox work
    assert sleeps == [2.0]*5


@pytest.mark.parametrize('remove_due_resample', [False, True])
@pytest.mark.asyncio
async def test_commit_between_empty_probe_and_claim_is_deliverable_before_sleep(
        installed_wake_schema, pg, monkeypatch, remove_due_resample):
    writer = installed_wake_schema
    committed = []
    delivered = []
    connect = store.connect

    class Adapter:
        def deliver(self, alert, _idempotency_key):
            delivered.append(alert.alert_id)

        def deliver_dispatcher_probe(self, *_args):
            pass

    def observe(reader, **_kwargs):
        assert reader.info.backend_pid != writer.info.backend_pid
        if not committed:
            # The sender already sampled the empty outbox. The producer
            # commits on its own connection before health observation returns.
            committed.append(outbox.enqueue(writer, idempotency_key='during-health',
                event_type='TEST', severity='CRITICAL', payload={}).alert_id)
        return AutomationHealth(healthy=True, installed=True, operational_ready=False,
                                enabled=False, policy_state='DISABLED')

    async def stop_at_first_sleep(stop, _seconds):
        stop.set()
        assert committed and delivered == committed, 'durable critical alert waited through another sleep'

    monkeypatch.setattr(alert_service.SentinelConfig, 'from_env',
                        lambda: SimpleNamespace(database_url=pg.sync_dsn))
    monkeypatch.setattr(alert_service, 'config_from_env', lambda: SimpleNamespace(
        alert_max_attempts=8, alert_claim_seconds=30,
        retry_base_seconds=1, retry_max_seconds=60))
    monkeypatch.setattr(alert_service, 'WebhookAlertAdapter', lambda *_args, **_kwargs: Adapter())
    monkeypatch.setattr(alert_service.feed_store, 'connect',
                        lambda *_args, **_kwargs: connect(pg.sync_dsn))
    monkeypatch.setattr(alert_service, 'read_health', observe)
    monkeypatch.setattr(alert_service, '_sleep_or_stop', stop_at_first_sleep)
    monkeypatch.setattr(outbox.NotificationHistoryRepair, 'run_if_due', lambda *_: None)
    for key in ('ALPACA_API_KEY','ALPACA_SECRET_KEY','SENTINEL_ALERT_PROGRESS_FD',
                'SENTINEL_WEB_PUSH_VAPID_PRIVATE_KEY','SENTINEL_WEB_PUSH_VAPID_PUBLIC_KEY',
                'SENTINEL_WEB_PUSH_VAPID_SUBJECT'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('SENTINEL_AUTOMATION_ALERT_WEBHOOK_URL', 'https://alerts.example.test/wake')

    if remove_due_resample:
        monkeypatch.setattr(alert_wake, 'delivery_due', lambda *_: False)
        with pytest.raises(AssertionError, match='durable critical alert waited'):
            await alert_service.run()
    else:
        assert await alert_service.run() == 0
