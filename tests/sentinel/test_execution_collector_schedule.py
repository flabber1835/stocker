"""The collector wakes for owned work or its independent heartbeat."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from threading import Event

import pytest

from sentinel import execution_collector as collector, local_paper
from sentinel.execution import fill_notifications
from tests.sentinel.test_operational_catalog_integration import cluster, conn


@pytest.mark.parametrize(('interval', 'job_elapsed', 'expected_wait'), [
    (30, 0, 15.0),
    (30, 28.75, 1.25),
    (30, 32, 2.0),
])
def test_collection_wait_uses_next_due_and_keeps_overrun_pause(
        monkeypatch, tmp_path, interval, job_elapsed, expected_wait):
    monkeypatch.delenv('SENTINEL_WEB_PUSH_VAPID_PRIVATE_KEY', raising=False)
    monkeypatch.delenv('ALPACA_BASE_URL', raising=False)
    monkeypatch.setenv(fill_notifications.SINCE_ENV, '2026-11-01T00:00:00Z')
    monkeypatch.setattr(fill_notifications, 'POLL_SECONDS', interval)
    monkeypatch.setattr(local_paper, 'enabled', lambda: False)
    monkeypatch.setattr(collector.signal, 'signal', lambda *_: None)
    monkeypatch.setattr(collector, 'HEARTBEAT', tmp_path/'heartbeat')
    now = 100.0
    waits = []
    launches = []

    class Stop:
        def is_set(self):
            return bool(waits)

        def wait(self, seconds):
            assert collector.HEARTBEAT.is_file()
            waits.append(seconds)

    def run_job(job, *args, **bounds):
        nonlocal now
        launches.append((job, args, bounds))
        now += job_elapsed
        return 'COLLECTED'

    assert collector.run(stopped=Stop(), runner=run_job, clock=lambda: now) == 0
    assert launches == [(collector.collect_once, ('FILL', 0),
                        {'timeout': 30, 'start_method': 'spawn'})]
    assert waits == [expected_wait]
    assert not collector.HEARTBEAT.exists()


def test_fill_runs_while_account_job_is_still_owned(monkeypatch, tmp_path):
    monkeypatch.delenv('SENTINEL_WEB_PUSH_VAPID_PRIVATE_KEY', raising=False)
    monkeypatch.delenv('SENTINEL_DATABASE_URL', raising=False)
    monkeypatch.delenv('ALPACA_BASE_URL', raising=False)
    monkeypatch.setenv(fill_notifications.SINCE_ENV, '2026-11-01T00:00:00Z')
    monkeypatch.setattr(fill_notifications, 'POLL_SECONDS', .02)
    monkeypatch.setattr(local_paper, 'enabled', lambda: True)
    monkeypatch.setattr(collector.signal, 'signal', lambda *_: None)
    monkeypatch.setattr(collector, 'HEARTBEAT', tmp_path/'heartbeat')
    stopped, account_active, observed_fill = Event(), Event(), Event()
    caught_up = []

    def run_job(_job, kind, *args, **bounds):
        if kind == 'ACCOUNT':
            account_active.set()
            caught_up.append(observed_fill.wait(1))
            stopped.set()
        elif kind == 'FILL' and account_active.is_set():
            observed_fill.set()
        return 'COLLECTED'

    assert collector.run(stopped=stopped, runner=run_job) == 0
    assert caught_up == [True]


@pytest.mark.parametrize(('job_elapsed', 'active_at', 'expected_reads', 'second_collection'), [
    (0, None, [30, 60, 90, 120, 150], 180),  # quiet through the hard limit
    (0, 5, [30, 60], 60),                   # market or work became active during skipped wakes
    (0, 45, [30, 60], 60),                  # change after the first quiet admission
    (0, 66, [30, 60, 90], 90),              # change during an established parked interval
    (45, 50, [45, 60], 60),                 # a slow account check consumed the first wake
])
def test_account_heartbeat_skips_admission_until_a_business_deadline(
        monkeypatch, tmp_path, job_elapsed, active_at, expected_reads, second_collection):
    monkeypatch.setenv('SENTINEL_DATABASE_URL', 'private-observer')
    monkeypatch.delenv('SENTINEL_SEC_CONTACT_EMAIL', raising=False)
    monkeypatch.delenv(fill_notifications.SINCE_ENV, raising=False)
    monkeypatch.delenv('ALPACA_BASE_URL', raising=False)
    monkeypatch.setattr(local_paper, 'enabled', lambda: True)
    monkeypatch.setattr(collector, 'HEARTBEAT', tmp_path/'heartbeat')
    now, reads, jobs, wakes = 0.0, [], [], []

    class Admission:
        def __init__(self, database_url):
            assert database_url == 'private-observer'

        def observe(self, read, *, default):
            assert read is collector._account_may_park and default is False
            reads.append(now)
            return active_at is None or now < active_at

        def close(self):
            pass

    class Stop:
        def is_set(self):
            return len(jobs) >= 2

        def wait(self, seconds):
            nonlocal now
            if not self.is_set():
                assert collector.HEARTBEAT.is_file()
                assert 0 <= seconds <= collector.IDLE_HEARTBEAT_SECONDS
                wakes.append(now)
                now += seconds

    def runner(job, kind, **bounds):
        nonlocal now
        assert (job, kind) == (collector.collect_once, 'ACCOUNT')
        jobs.append(now)
        now += job_elapsed
        return 'COLLECTED'

    monkeypatch.setattr(collector, '_PaperAdmission', Admission)
    collector._run_collections(stopped=Stop(), runner=runner, clock=lambda: now)
    assert jobs == [0, second_collection]
    assert reads == expected_reads
    assert job_elapsed or 15 in wakes


@pytest.mark.parametrize(('minutes_to_open', 'state', 'clear', 'allowed'), [
    (120, 'WAITING_OPEN', True, True),
    (10, 'WAITING_OPEN', True, False),
    (120, 'WAITING_OPEN', False, False),
    (120, 'RETRY_WAIT', True, False),
])
def test_only_proved_closed_account_waits_may_slow(
        monkeypatch, minutes_to_open, state, clear, allowed):
    from sentinel.feed import calendar

    opening, _ = calendar.session_window('2026-12-07')
    now = opening.astimezone(timezone.utc) - timedelta(minutes=minutes_to_open)
    owner = SimpleNamespace(deployment_id='d', broker='alpaca',
                            broker_account_id='PA1', takeover_epoch=0)
    monkeypatch.setattr(local_paper, 'bound_account', lambda conn: owner)
    conn = SimpleNamespace(execute=lambda *args: SimpleNamespace(
        fetchone=lambda: (state, None, opening + timedelta(minutes=1), None, clear)))
    assert collector._account_may_park(conn, now=now) is allowed


def test_current_and_ambiguous_blocks_veto_an_established_quiet_account(conn, monkeypatch):
    from sentinel import binding
    from sentinel.automation import cycle_selection, store
    from sentinel.automation.model import ControlBinding

    monkeypatch.setenv(local_paper.MODE_ENV, local_paper.MODE)
    monkeypatch.setenv(local_paper.ACCOUNT_ENV, 'PAcollector')
    monkeypatch.setenv('ALPACA_BASE_URL', 'https://paper-api.alpaca.markets')
    owner = binding.bind(conn, deployment_id='collector', broker='alpaca',
                         broker_account_id='PAcollector')
    reviewed = ControlBinding(deployment_id=owner.deployment_id, broker=owner.broker,
        broker_account_id=owner.broker_account_id, takeover_epoch=owner.takeover_epoch,
        certificate_sha256='c'*64, rollout_mode='PINNED_1_00', rollout_version=1,
        config_sha256='d'*64)
    store.activate(conn, binding=reviewed, actor='operator', reason='collector fixture')
    control = store.release_kill(conn, expected_binding=reviewed, actor='operator',
                                 reason='collector fixture')
    for _ in range(3):
        store.engage_kill(conn, actor='operator', reason='retained predecessor fixture')
        control = store.release_kill(conn, expected_binding=reviewed, actor='operator',
                                     reason='retained predecessor fixture')
    permit = store.acquire_lease(conn, holder_id='worker', lease_seconds=30)
    store.record_authority_verdict(conn, verdict='PASS', detail='collector fixture',
        holder_id=permit.holder_id, fence_token=permit.fence_token,
        control_generation=permit.control_generation)
    now = datetime(2026, 12, 6, 23, tzinfo=timezone.utc)
    conn.execute("""
        INSERT INTO sentinel_automation_cycles (cycle_id,state,decision_session,effective_session,
            deployment_id,broker,broker_account_id,takeover_epoch,control_generation,
            certificate_sha256,rollout_mode,rollout_version,config_sha256,decision_close_at,
            prepare_at,execution_open_at,execute_at,execution_close_at,next_wake_at,last_fence_token)
        VALUES ('current','WAITING_OPEN','2026-12-04','2026-12-07','collector','alpaca','PAcollector',
            %s,%s,%s,'PINNED_1_00',1,%s,'2026-12-04T21:00Z','2026-12-05T04:45Z',
            '2026-12-07T14:30Z','2026-12-07T14:31Z','2026-12-07T21:00Z','2026-12-07T14:31Z',%s)
        """, (owner.takeover_epoch, control.generation, reviewed.certificate_sha256,
              reviewed.config_sha256, permit.fence_token))
    conn.execute("""
        INSERT INTO sentinel_automation_cycles (cycle_id,state,decision_session,effective_session,
            deployment_id,broker,broker_account_id,takeover_epoch,control_generation,
            certificate_sha256,rollout_mode,rollout_version,config_sha256,decision_close_at,
            prepare_at,execution_open_at,execute_at,execution_close_at,last_fence_token)
        SELECT 'blocked-' || old.generation,'BLOCKED',old.decision_session::date,
            old.effective_session::date,c.deployment_id,c.broker,c.broker_account_id,
            c.takeover_epoch,old.generation,
            c.certificate_sha256,c.rollout_mode,c.rollout_version,c.config_sha256,
            old.decision_close::timestamptz,
            (old.decision_session::date + INTERVAL '1 day 4 hours 45 minutes') AT TIME ZONE 'UTC',
            (old.effective_session::date + TIME '14:30') AT TIME ZONE 'UTC',
            (old.effective_session::date + TIME '14:31') AT TIME ZONE 'UTC',
            (old.effective_session::date + TIME '21:00') AT TIME ZONE 'UTC',old.generation
        FROM sentinel_automation_cycles c CROSS JOIN (VALUES
            (1,'2026-11-27','2026-11-30','2026-11-27T18:00Z'),
            (2,'2026-11-30','2026-12-01','2026-11-30T21:00Z'),
            (3,'2026-12-01','2026-12-02','2026-12-01T21:00Z'),
            (4,'2026-12-02','2026-12-03','2026-12-02T21:00Z'),
            (5,'2026-12-03','2026-12-04','2026-12-03T21:00Z')
        ) old(generation,decision_session,effective_session,decision_close)
        WHERE c.cycle_id='current'
        """)
    conn.execute("""
        INSERT INTO sentinel_automation_cycle_events
            (cycle_id,from_state,to_state,control_generation,fence_token)
        SELECT cycle_id,'PREPARING','BLOCKED',control_generation,last_fence_token
        FROM sentinel_automation_cycles WHERE state='BLOCKED'
        """)
    conn.commit()

    with conn.transaction(force_rollback=True):
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        assert collector._account_may_park(conn, now=now)

    with conn.transaction(force_rollback=True):
        # An adopted older cycle was blocked by the current generation. Its
        # origin and exact account still match the historical cohort.
        conn.execute("UPDATE sentinel_automation_cycle_events SET control_generation=%s "
                     "WHERE cycle_id='blocked-5'", (control.generation,))
        assert not collector._account_may_park(conn, now=now)
        with monkeypatch.context() as mutant:
            mutant.setattr(cycle_selection, 'BLOCKED_EVENT_SQL', 'FALSE')
            assert collector._account_may_park(conn, now=now)

    with conn.transaction(force_rollback=True):
        conn.execute("UPDATE sentinel_automation_cycle_events SET control_generation=%s "
                     "WHERE cycle_id='blocked-5'", (control.generation+1,))
        assert not collector._account_may_park(conn, now=now)
        conn.execute("UPDATE sentinel_automation_cycles SET historical_state_only=TRUE "
                     "WHERE cycle_id='blocked-5'")
        assert collector._account_may_park(conn, now=now)

    rejected = (
        "DELETE FROM sentinel_automation_cycle_events WHERE cycle_id='blocked-5'",
        "UPDATE sentinel_automation_cycle_events SET to_state='SUPERSEDED' WHERE cycle_id='blocked-5'",
        "UPDATE sentinel_automation_cycle_events SET fence_token=fence_token+1 WHERE cycle_id='blocked-5'",
        "UPDATE sentinel_automation_cycles SET state='RETRY_WAIT' WHERE cycle_id='blocked-5'",
        "UPDATE sentinel_automation_control SET generation=generation+1",
        "UPDATE sentinel_automation_control SET kill_switch_engaged=TRUE",
        "UPDATE sentinel_automation_control SET authority_verdict='FAIL'",
        """INSERT INTO sentinel_commands (client_key,plan_id,security_id,deployment_id,broker,
             broker_account_id,takeover_epoch,symbol,side,quantity,state)
             VALUES ('collector-unknown','private-plan','security','other','alpaca',
                     'PAother',1,'AAA','BUY',1,'UNKNOWN')""",
    )
    for mutation in rejected:
        with conn.transaction(force_rollback=True):
            conn.execute(mutation)
            assert not collector._account_may_park(conn, now=now), mutation
