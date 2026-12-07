"""A quiescent real PostgreSQL worker skips only the no-action scheduler tick."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import inspect
import textwrap
from threading import Event
from types import SimpleNamespace

import psycopg
from psycopg.pq import TransactionStatus
import pytest

from sentinel import operational_schema
from sentinel.authority.verdict_timing import FRESHNESS, renewal_age
from sentinel.automation import parked_wait, schedule, service, store
from sentinel.automation.model import BackupProofBusy, CycleState, TickAction, StaleLeaderRefused
from sentinel.backup_guard import BackupProofBusyReason
from sentinel.feed import store as feed_store
from tests.sentinel.test_automation_runtime import production
from tests.sentinel.test_automation_service import (
    THURSDAY_BEFORE_OPEN, binding, config, execution_success, service_for,
)
from tests.sentinel.test_operational_catalog_integration import cluster, conn


@pytest.fixture
def parked_database(conn):
    # The catalog fixture creates a disposable database with both canonical
    # base schemas. Install the same qualified extensions as the runtime.
    operational_schema.install_quiescent(conn)
    return conn


@pytest.mark.asyncio
async def test_committed_kill_wakes_registered_socket_before_poll_timeout(parked_database):
    conn = parked_database
    cfg = config()
    expected = binding(cfg).model_copy(update={'broker': 'alpaca'})
    store.activate(conn, binding=expected, actor='operator', reason='wakeup test')
    store.release_kill(conn, expected_binding=expected, actor='operator', reason='wakeup test')
    conn.rollback()
    assert parked_wait.listen(conn)
    try:
        asyncio.get_running_loop().add_reader(conn.fileno(), lambda: None)
    except NotImplementedError:
        pytest.skip('event loop does not support socket watches')
    asyncio.get_running_loop().remove_reader(conn.fileno())
    task = asyncio.create_task(parked_wait.wait_for_change(conn, asyncio.Event(), 10, listening=True))
    try:
        await asyncio.sleep(0)
        with psycopg.connect(conn.info.dsn) as other:
            store.engage_kill(other, actor='operator', reason='wakeup test')
        await asyncio.wait_for(task, timeout=2)
        assert store.load_control(conn).kill_switch_engaged
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_changed_preflight_guard_has_executable_falsifier(monkeypatch):
    runtime = service_for(config())
    now = datetime.now(timezone.utc)
    due = now + timedelta(days=1)
    obligation = runtime._schedule(now)
    prior = parked_wait.Observation('cycle', now, ('prior-control-version',),
                                    authority_checked_at=now)
    changed = replace(prior, versions=('committed-control-version',))
    idle = parked_wait.ParkedWait.begin(prior, now=now, monotonic=0,
                                       due=due, obligation=obligation)
    cycle = SimpleNamespace(state=CycleState.WAITING_OPEN, execute_at=due)
    args = dict(active=idle, waiting_cycle=cycle, permit=object(),
                stop=asyncio.Event(), clock=lambda: now)
    monkeypatch.setattr(parked_wait, 'observe', lambda *_, **__: changed)

    def refuse_surrender(*_, **__):
        pytest.fail('surrendered the live fence against a stale proof')

    monkeypatch.setattr(store, 'park_lease', refuse_surrender)
    assert not await runtime._wait_without_lease(object(), **args)

    source = textwrap.dedent(inspect.getsource(service.AutomationService._wait_without_lease))
    guard = 'or before.versions != active.head.versions'
    assert source.count(guard) == 1
    definitions = dict(vars(service))
    exec(source.replace(guard, ''), definitions)
    with pytest.raises(pytest.fail.Exception, match='surrendered the live fence'):
        await definitions['_wait_without_lease'](runtime, object(), **args)


@pytest.mark.asyncio
@pytest.mark.parametrize(('phase', 'change'), [
    *[('open', change) for change in ('control_event', 'takeover', 'due', 'stop', 'authority_refresh')],
    ('open', 'equity'), ('close', 'equity'),
    ('open', 'cash'), ('close', 'cash'),
    ('open', 'mixed'), ('close', 'mixed'),
])
async def test_released_wait_requires_new_fence_before_acting(parked_database, monkeypatch, phase, change):
    await _assert_released_wait(parked_database, monkeypatch, phase, change)


@pytest.mark.asyncio
async def test_released_valuation_reuse_requires_the_counter_witness(parked_database, monkeypatch):
    with pytest.raises(AssertionError, match='equity-only append interrupted the parked wait'):
        await _assert_released_wait(parked_database, monkeypatch, 'open', 'equity',
                                    omit_valuation_witness=True)


def _record_account_sample(conn, expected, *, equity, cash, observed_at):
    conn.execute("""
        INSERT INTO sentinel_broker_account_evidence
            (broker,broker_account_id,status,flags,equity,cash,buying_power,multiplier,observed_at)
        VALUES(%s,%s,'ACTIVE','{}'::jsonb,%s,%s,50,1,%s)
        """, (expected.broker, expected.broker_account_id, equity, cash, observed_at))


def _account_revisions(conn):
    return conn.execute("""
        SELECT r.revision,v.revision
        FROM sentinel_operational_read_revisions r CROSS JOIN sentinel_paper_valuation_revision v
        WHERE r.scope='PAPER' AND v.id=1
        """).fetchone()


async def _assert_released_wait(conn, monkeypatch, phase, change, *, omit_valuation_witness=False):
    cfg = config()
    if phase == 'close':
        cfg = cfg.model_copy(update={'retry_base_seconds': 30})
    expected = binding(cfg).model_copy(update={'broker': 'alpaca'})
    store.activate(conn, binding=expected, actor='operator', reason='release test')
    store.release_kill(conn, expected_binding=expected, actor='operator', reason='release test')
    if phase == 'close':
        def refresh(_context):
            raise BackupProofBusy('private close backup proof busy',
                                  reason=BackupProofBusyReason.FRONTIER_CHANGED)

        scheduler = service_for(cfg, refresh=refresh)
        waiting_state = CycleState.RETRY_WAIT
        initial_action = TickAction.RETRY_SCHEDULED
    else:
        scheduler = service_for(cfg)
        waiting_state = CycleState.WAITING_OPEN
        initial_action = TickAction.WAITING
    actual = datetime.now(timezone.utc)
    obligation = schedule.for_clock(actual + timedelta(days=7), cfg)
    now = obligation.prepare_at + timedelta(seconds=1)
    for _ in range(4):
        prepared = await scheduler.tick(conn, now=now)
        if prepared.action is initial_action and prepared.cycle.state is waiting_state:
            break
    assert prepared.action is initial_action and prepared.cycle.state is waiting_state
    if phase == 'close':
        assert prepared.cycle.plan_id is None and parked_wait.close_retry(prepared.cycle)
        now += timedelta(seconds=1)
        prepared = await scheduler.tick(conn, now=now)
        assert prepared.action is TickAction.WAITING and prepared.cycle.state is waiting_state
    permit = prepared.permit
    conn.rollback()
    store.record_authority_verdict(conn, verdict='PASS', detail='private qualified control',
        holder_id=permit.holder_id, fence_token=permit.fence_token,
        control_generation=permit.control_generation)
    store.register_instance(conn, instance_id=permit.holder_id, state='WAITING')
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(scheduler, '_schedule', lambda _: obligation)
    if change == 'due':
        execute_at = now + parked_wait.PREWARM_LEAD + timedelta(seconds=3)
        prepared = prepared.model_copy(update={
            'cycle': prepared.cycle.model_copy(update={'execute_at': execute_at})})
    account_change = change in {'equity', 'cash', 'mixed'}
    if account_change:
        _record_account_sample(conn, expected, equity=100, cash=50,
                               observed_at=actual - timedelta(seconds=2))
        conn.commit()
        initial_revisions = _account_revisions(conn)
        assert initial_revisions is not None
        conn.rollback()
    witness = parked_wait.observe

    def sample(connection, owner, *, now, maximum_clock_skew_seconds, **kwargs):
        head = witness(connection, owner, now=now,
                       maximum_clock_skew_seconds=maximum_clock_skew_seconds, **kwargs)
        return replace(head, valuation=None) if head is not None and omit_valuation_witness else head

    monkeypatch.setattr(parked_wait, 'observe', sample)
    monkeypatch.setattr(parked_wait, 'OBSERVATION_SECONDS', .01)
    monkeypatch.setattr(parked_wait, 'listen', lambda _: False)
    head = sample(conn, permit, now=now, maximum_clock_skew_seconds=5)
    assert head is not None
    due = parked_wait.eligible_until(prepared, now=now, allow_planless=True)
    assert due is not None
    active = parked_wait.ParkedWait.begin(head, now=now, monotonic=0,
        due=due, obligation=scheduler._schedule(now))
    released = []
    stop = asyncio.Event()

    if change == 'authority_refresh':
        # The live control hook persists an unchanged PASS after the outer
        # scheduler bracket. Its physical version still changes.
        store.record_authority_verdict(conn, verdict='PASS', detail='private qualified control',
            holder_id=permit.holder_id, fence_token=permit.fence_token,
            control_generation=permit.control_generation)
        assert not await scheduler._wait_without_lease(conn, active=active,
            waiting_cycle=prepared.cycle, permit=permit, clock=lambda: now, stop=stop)
        same_permit, _ = store.require_leader_with_control(conn, permit)
        assert same_permit.fence_token == permit.fence_token
        refreshed = sample(conn, same_permit, now=now, maximum_clock_skew_seconds=5)
        assert refreshed is not None and refreshed.versions != head.versions
        active = parked_wait.ParkedWait.begin(refreshed, now=now, monotonic=0,
            due=prepared.cycle.execute_at, obligation=scheduler._schedule(now))

    async def wake(awaitable, **_):
        nonlocal now
        awaitable.close()
        with psycopg.connect(conn.info.dsn) as other:
            lease = other.execute('SELECT l.fence_token,l.expires_at,i.state '
                'FROM sentinel_automation_lease l JOIN sentinel_automation_service_instances i '
                'ON i.instance_id=l.holder_id').fetchone()
            other.rollback()
            assert lease == (permit.fence_token + 1, parked_wait.RELEASED_AT, 'PARKED')
            with pytest.raises(StaleLeaderRefused):
                store.require_leader_with_control(other, permit)
            released.append(lease)
            if account_change and len(released) == 1:
                _record_account_sample(other, expected, equity=103, cash=49 if change == 'cash' else 50,
                                       observed_at=actual - timedelta(seconds=1))
                if change == 'mixed':
                    other.execute('UPDATE public.sentinel_rollout_state SET version=version WHERE id=1')
                other.commit()
                paper, valuation = _account_revisions(other)
                assert paper == initial_revisions[0] + (2 if change == 'mixed' else 1)
                assert valuation == initial_revisions[1] + (0 if change == 'cash' else 1)
            elif change == 'control_event':
                other.execute('UPDATE sentinel_automation_events SET detail=detail')
                other.commit()
            elif change == 'takeover':
                with pytest.raises(store.SchedulerAlreadyOwned):
                    store.acquire_lease(other, holder_id='unattended-secondary',
                        lease_seconds=30, respect_parked_owner=True)
                standby = service_for(cfg, holder='unattended-secondary')
                standby._released_wait_enabled = True
                waiting = await standby.tick(other, now=now)
                assert waiting.action is TickAction.WAITING and waiting.permit is None
                assert 'park' in waiting.reason.lower()
                replacement = store.acquire_lease(other, holder_id='independent', lease_seconds=30)
                assert replacement.fence_token > lease[0]
            elif change == 'due':
                now = prepared.cycle.execute_at - parked_wait.PREWARM_LEAD
            else:
                stop.set()
        raise TimeoutError()

    monkeypatch.setattr(asyncio, 'wait_for', wake)
    assert await scheduler._wait_without_lease(conn, active=active, waiting_cycle=prepared.cycle,
        permit=permit, clock=lambda: now, stop=stop)
    if change == 'equity':
        assert len(released) == 2, 'equity-only append interrupted the parked wait'
    else:
        assert len(released) == 1, 'a material change kept the parked wait intact'
    if change in {'stop', 'authority_refresh', 'equity'}:
        row = conn.execute('SELECT state FROM sentinel_automation_service_instances WHERE instance_id=%s',
                           (permit.holder_id,)).fetchone()
        assert row == ('STOPPED',)
        replacement = store.acquire_lease(conn, holder_id='unattended-secondary',
            lease_seconds=30, respect_parked_owner=True)
        assert replacement.fence_token == permit.fence_token + 2
    elif change != 'takeover':
        fresh = store.acquire_lease(conn, holder_id=permit.holder_id, lease_seconds=30)
        assert fresh.fence_token == permit.fence_token + 2


@pytest.mark.asyncio
@pytest.mark.parametrize('wake', ['deadline', 'change', 'cancel_falsifier'])
async def test_production_scheduler_reacquires_and_publishes_before_parking_again(
        parked_database, monkeypatch, wake):
    conn = parked_database
    cfg = config()
    expected = binding(cfg).model_copy(update={'broker': 'alpaca'})
    store.activate(conn, binding=expected, actor='operator', reason='renewal test')
    store.release_kill(conn, expected_binding=expected, actor='operator', reason='renewal test')
    composition = production(cfg)
    composition.sentinel_config = replace(composition.sentinel_config, database_url=conn.info.dsn)
    scheduler = composition.service
    fixtures = service_for(cfg)
    scheduler.refresh, scheduler.prepare = fixtures.refresh, fixtures.prepare
    scheduler.recover = fixtures.recover
    scheduler.callback_authority = scheduler.notify = scheduler.terminal = None

    offset = timedelta()

    def clock():
        return datetime.now(timezone.utc) + offset

    start = clock()
    session = schedule.for_clock(start + timedelta(days=7), cfg).model_copy(update={
        'decision_close_at': start - timedelta(hours=1),
        'prepare_at': start - timedelta(minutes=1),
        'execution_open_at': start + timedelta(hours=1),
        'execute_at': start + timedelta(hours=1, minutes=1),
        'execution_close_at': start + timedelta(hours=6),
    })
    monkeypatch.setattr(scheduler, '_schedule', lambda _: session)
    monkeypatch.setattr(parked_wait, 'STARTUP_ACTIVE_SECONDS', 0)
    monkeypatch.setattr(parked_wait, 'listen', lambda _: False)
    for _ in range(4):
        prepared = await scheduler.tick(conn, now=clock())
    assert prepared.cycle.state is CycleState.WAITING_OPEN
    conn.rollback()

    # A recent PASS on the current fence is valid but already old enough that
    # the authority renewal must precede both normal park boundaries.
    age = renewal_age(min(cfg.heartbeat_seconds, cfg.control_poll_seconds))
    original = conn.execute('UPDATE sentinel_automation_control '
        "SET authority_verdict='PASS', authority_detail='private qualified control', "
        'authority_checked_at=clock_timestamp()-%s '
        'RETURNING authority_checked_at', (age - timedelta(seconds=30),)).fetchone()[0]
    conn.commit()

    released = []
    flights = []
    stop = asyncio.Event()
    original_acquire = store.acquire_lease

    def acquire(connection, **kwargs):
        if released and not flights:
            with feed_store.connect(conn.info.dsn) as probe:
                row = probe.execute('''
                    SELECT l.fence_token,l.expires_at,i.state,i.next_wake_at
                    FROM sentinel_automation_lease l
                    JOIN sentinel_automation_service_instances i ON i.instance_id=l.holder_id
                    ''').fetchone()
                assert row == (released[0], parked_wait.RELEASED_AT, 'PARKED', original + age)
        return original_acquire(connection, **kwargs)

    monkeypatch.setattr(store, 'acquire_lease', acquire)
    certificate = SimpleNamespace(certificate_sha256=expected.certificate_sha256)
    monkeypatch.setattr(composition, '_idle_current_facts',
                        lambda c, _: (store.load_control(c), certificate))
    monkeypatch.setattr(composition, '_idle_observation_subject_current', lambda *_: True)
    monkeypatch.setattr(composition, '_assert_cycle_authority', lambda *_, **__: None)
    monkeypatch.setattr(composition, '_idle_attestation_current',
                        lambda *_: not released or composition._idle_attestation is not None)

    class Flight:
        stage = 'SIGNED_AUTHORITY_PUBLICATION'
        timeout_seconds = 25
        backend_pid = None
        elapsed_seconds = 0
        error = None
        value = {'status': 'PASS', 'certificate_sha256': expected.certificate_sha256,
                 'publication_head': {'version': 1}}

        def __init__(self, permit):
            self.permit = permit
            self.finished = Event()
            self.cancelled = Event()

        def stop(self):
            pytest.fail('parking cancelled the admitted authority renewal')

    def start_flight(control, permit, observed_at):
        assert released and permit.fence_token == released[0] + 1
        flight = Flight(permit)
        flights.append(flight)
        composition._idle_authority_flight = (
            flight, composition._idle_attestation_key(control, permit), observed_at)
        return flight

    monkeypatch.setattr(composition, '_start_idle_authority_observer', start_flight)
    pending_ticks = 0

    async def sleep(_):
        nonlocal pending_ticks
        if len(released) == len(flights) == 1 and not flights[0].finished.is_set():
            with feed_store.connect(conn.info.dsn) as probe:
                store.require_leader(probe, flights[0].permit)
                assert store.load_control(probe).authority_checked_at == original
            pending_ticks += 1
            if pending_ticks == 4:
                flights[0].finished.set()

    async def wait_for_change(connection, _stop, _delay, *, listening):
        nonlocal offset
        with connection.transaction(force_rollback=True):
            token, due, checked = connection.execute('''
                SELECT l.fence_token,i.next_wake_at,c.authority_checked_at
                FROM sentinel_automation_lease l
                JOIN sentinel_automation_service_instances i ON i.instance_id=l.holder_id
                JOIN sentinel_automation_control c ON c.id=l.id
                WHERE i.state='PARKED' AND l.expires_at=%s
                ''', (parked_wait.RELEASED_AT,)).fetchone()
        released.append(token)
        assert due == checked + age
        if len(released) == 1:
            assert checked == original and due < original + FRESHNESS
            if wake == 'deadline':
                offset += due - clock()
            else:
                conn.execute('UPDATE sentinel_automation_events SET detail=detail')
                conn.commit()
        else:
            assert token == released[0] + 2
            assert checked > original
            stop.set()

    monkeypatch.setattr(parked_wait, 'wait_for_change', wait_for_change)

    async def run():
        await scheduler.run(lambda: feed_store.connect(conn.info.dsn), stop=stop,
            clock=clock, sleep=sleep, control_wake=composition.bounded_control_wake,
            park_verified_waits=True, release_verified_lease=True, max_ticks=20)

    if wake == 'cancel_falsifier':
        def cancel_as_before():
            composition._stop_idle_authority_observer()
            return True

        monkeypatch.setattr(scheduler, 'before_park', cancel_as_before)
        with pytest.raises(pytest.fail.Exception, match='parking cancelled the admitted authority renewal'):
            await run()
    else:
        await run()
        assert len(released) == 2 and len(flights) == 1 and pending_ticks == 4
        assert flights[0].finished.is_set() and not flights[0].cancelled.is_set()
        assert conn.execute('SELECT count(*) FROM sentinel_commands').fetchone() == (0,)


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['stable', 'cycle', 'history', 'unknown', 'kill',
                                    'due', 'clock', 'expiry', 'hook', 'hook_clock',
                                    'connection', 'retained_read', 'old_inventory',
                                    'blocked_elsewhere', 'sampling_clock',
                                    'completion_clock', 'changed_after_tick'])
async def test_parked_worker_keeps_control_and_resumes_for_real_work(
        parked_database, monkeypatch, change):
    conn = parked_database
    cfg = config()
    expected = binding(cfg).model_copy(update={'broker': 'alpaca'})
    store.activate(conn, binding=expected, actor='operator', reason='park test')
    store.release_kill(conn, expected_binding=expected, actor='operator', reason='park test')
    async def execute(context):
        result = execution_success(context)
        result['diagnostic'] = {'private_callback_cycle': context.cycle.cycle_id}
        return result

    runtime = service_for(cfg, execute=execute)
    future = datetime.now(timezone.utc) + timedelta(days=7)
    obligation = schedule.for_clock(future, cfg)
    now = obligation.prepare_at + timedelta(seconds=1)
    for _ in range(4):
        prepared = await runtime.tick(conn, now=now)
    assert prepared.cycle.state is CycleState.WAITING_OPEN
    cycle_id = prepared.cycle.cycle_id
    real_observe = parked_wait.observe
    conn.rollback()  # Drop the committed transition's fixture-only reload.

    def older_cycle(state):
        older = schedule.for_clock(future - timedelta(days=7), cfg)
        spec = runtime._spec(store.load_control(conn), older)
        row = store.create_cycle(conn, permit=prepared.permit, spec=spec, config=cfg)
        return store.transition_cycle(conn, permit=prepared.permit,
                                      cycle_id=row.cycle_id, to_state=state)

    if change == 'old_inventory':
        older = older_cycle(CycleState.SUPERSEDED)
        # The native query is about waiting admission. This synthetic terminal
        # archive exceeds the old global limit outside the current lineage.
        conn.execute("""INSERT INTO sentinel_automation_cycle_events
            (cycle_id,from_state,to_state,control_generation,fence_token,detail)
            SELECT %s,'SUPERSEDED','SUPERSEDED',%s,%s,'{}'::jsonb
            FROM generate_series(1,%s)""",
            (older.cycle_id, older.control_generation, older.last_fence_token,
             parked_wait.MAX_EVENTS + 1))
        conn.commit()

    actual = real_observe(conn, prepared.permit, now=datetime.now(timezone.utc),
                          maximum_clock_skew_seconds=5)
    assert actual is not None and actual.cycle_id == cycle_id
    retained_reads = []
    independent_reads = []
    next_clock = None
    interrupted_bracket = []

    def clock():
        nonlocal next_clock
        if next_clock is None:
            return now
        sample_at, next_clock = next_clock, None
        return sample_at

    def sample(connection, permit, *, now, maximum_clock_skew_seconds, **kwargs):
        nonlocal next_clock
        # The canonical schedule fixture has a synthetic host time. The SQL
        # still exercises its real live lease and MVCC witnesses.
        if retained_reads and not independent_reads:
            assert connection is not retained_reads[0] and connection.read_only
            assert retained_reads[0].info.transaction_status == TransactionStatus.INTRANS
            independent_reads.append(connection)
        value = real_observe(connection, permit, now=datetime.now(timezone.utc),
                             maximum_clock_skew_seconds=5, **kwargs)
        if change == 'sampling_clock' and len(tick_outcomes) == 1 and not interrupted_bracket:
            assert value is not None
            next_clock = now - timedelta(seconds=1)
            interrupted_bracket.append(change)
        return None if value is None else replace(value, database_at=now)

    real_observe_after_tick = parked_wait.observe_after_tick

    def observe_after_tick(*args, now, **kwargs):
        nonlocal next_clock
        value = real_observe_after_tick(*args, now=now, **kwargs)
        if len(tick_outcomes) == 2 and change in {'completion_clock', 'changed_after_tick'}:
            assert value is not None
            interrupted_bracket.append(change)
            if change == 'completion_clock':
                next_clock = now - timedelta(seconds=1)
            else:
                value = replace(value, versions=(*value.versions, 'changed-fence'))
        return value

    monkeypatch.setattr(parked_wait, 'observe', sample)
    monkeypatch.setattr(parked_wait, 'observe_after_tick', observe_after_tick)
    monkeypatch.setattr(runtime, '_assert_clock_skew', lambda **kwargs: kwargs['now'])
    real_tick = runtime.tick
    tick_outcomes = []
    progress = []
    hooks = []
    lost_connection = False
    history_queries = []
    previous_history_count = 0

    execute_sql = psycopg.Connection.execute

    def count_history(connection, query, params=None, **options):
        if 'WITH versions AS MATERIALIZED' in str(query):
            if 'FROM public.sentinel_automation_cycle_events' in str(query):
                history_queries.append('cycle')
            elif 'FROM public.sentinel_automation_events' in str(query):
                history_queries.append('control')
        return execute_sql(connection, query, params, **options)

    monkeypatch.setattr(psycopg.Connection, 'execute', count_history)

    async def tick(connection, **kwargs):
        result = await real_tick(connection, **kwargs)
        tick_outcomes.append(result.action)
        if change == 'retained_read' and len(tick_outcomes) == 2:
            # Recovered lineage can return from its last ordinary read with
            # this same transaction state. The next witness must own its read.
            connection.execute('SELECT 1')
            retained_reads.append(connection)
        return result

    real_heartbeat = store.heartbeat_lease

    def pulse(connection, **kwargs):
        result = real_heartbeat(connection, **kwargs)
        progress.append(result.fence_token)
        return result

    async def control_wake(connection):
        nonlocal now
        hooks.append(len(progress))
        if len(hooks) == 3 and change in {'hook', 'hook_clock'}:
            due = now + timedelta(seconds=.25)
            if change == 'hook_clock':
                now -= timedelta(seconds=1)
            return due

    async def sleep(seconds):
        nonlocal now, previous_history_count
        assert seconds >= 0
        recent_history = history_queries[previous_history_count:]
        previous_history_count = len(history_queries)
        if len(hooks) != 3:
            return
        if interrupted_bracket:
            assert len(tick_outcomes) == 3, 'an invalid bracket skipped the canonical tick'
            return
        if change == 'connection' and lost_connection:
            assert seconds == min(cfg.heartbeat_seconds, cfg.control_poll_seconds)
            return
        assert len(tick_outcomes) == 2, 'third wake did not park'
        assert hooks[2] - hooks[1] == 2, 'parked iteration performed an extra pre-hook pulse'
        wake_updates = 1 if change in {'hook', 'hook_clock'} else 0
        assert len(progress) - hooks[2] == wake_updates
        assert recent_history == ['control'] * (1 + wake_updates), (
            'park performed history reads outside its lease pulses')
        if change == 'cycle':
            conn.execute('UPDATE sentinel_automation_cycles SET updated_at=updated_at '
                         'WHERE cycle_id=%s', (cycle_id,))
        elif change == 'history':
            conn.execute('UPDATE sentinel_automation_cycle_events SET detail=detail '
                         'WHERE cycle_id=%s', (cycle_id,))
        elif change == 'unknown':
            conn.execute("INSERT INTO sentinel_commands(client_key,plan_id,security_id,"
                "deployment_id,broker,broker_account_id,takeover_epoch,symbol,side,quantity,state) "
                "VALUES('private-uncertain','private-plan','security-1','sentinel-a','alpaca',"
                "'paper-account-1',1,'AAA','BUY',1,'UNKNOWN')")
        elif change == 'kill':
            store.engage_kill(conn, actor='operator', reason='test waiting invalidation')
        elif change == 'due':
            now = prepared.cycle.execute_at
        elif change == 'clock':
            now -= timedelta(seconds=1)
        elif change == 'expiry':
            now += timedelta(seconds=parked_wait.SECONDS)
        elif change == 'hook':
            assert seconds == .25
        elif change == 'hook_clock':
            assert seconds == 0
        elif change == 'blocked_elsewhere':
            older_cycle(CycleState.BLOCKED)
        conn.commit()

    monkeypatch.setattr(runtime, 'tick', tick)
    monkeypatch.setattr(store, 'heartbeat_lease', pulse)

    def connect():
        nonlocal lost_connection
        if change == 'connection' and len(hooks) == 3 and not lost_connection:
            lost_connection = True
            raise psycopg.OperationalError('connection refused')
        return feed_store.connect(conn.info.dsn)

    assert await runtime.run(connect, stop=asyncio.Event(),
            clock=clock, sleep=sleep, control_wake=control_wake,
            park_verified_waits=True, max_ticks=4) == 4
    assert len(hooks) == 4
    assert len(tick_outcomes) == (
        2 if change in {'stable', 'hook', 'retained_read', 'old_inventory'} else 3)
    if change in {'sampling_clock', 'completion_clock', 'changed_after_tick'}:
        assert interrupted_bracket == [change]
    if change == 'kill':
        assert tick_outcomes[-1] is TickAction.INERT
    if change == 'blocked_elsewhere':
        assert tick_outcomes[-1] is TickAction.BLOCKED
    if change == 'connection':
        assert lost_connection
    if change == 'retained_read':
        assert len(independent_reads) == 1 and independent_reads[0].closed
    durable = store.load_cycle(conn, cycle_id)
    if change == 'due':
        assert (tick_outcomes[-1], durable.state) == (TickAction.EXECUTED, CycleState.SUCCEEDED), (
            durable.failure_code, durable.failure_detail)
        assert durable.diagnostic['private_callback_cycle'] == cycle_id
    else:
        assert 'private_callback_cycle' not in durable.diagnostic
    assert set(progress) == {prepared.permit.fence_token}


@pytest.mark.asyncio
async def test_native_cycle_version_guard_has_executed_falsifier(parked_database, monkeypatch):
    source = textwrap.dedent(inspect.getsource(parked_wait.ParkedWait.advance))
    guard = 'and head.same_wait_authority(self.head)'
    assert source.count(guard) == 1
    definitions = dict(vars(parked_wait))
    exec(source.replace(guard, ''), definitions)
    monkeypatch.setattr(parked_wait.ParkedWait, 'advance', definitions['advance'])
    with pytest.raises(AssertionError):
        await test_parked_worker_keeps_control_and_resumes_for_real_work(
            parked_database, monkeypatch, 'cycle')


def _assert_parked_clock_cannot_regress_above_the_initial_anchor(clock):
    start = THURSDAY_BEFORE_OPEN
    obligation = schedule.for_clock(start, config())
    head = parked_wait.Observation('private-cycle', start, ())
    parked = parked_wait.ParkedWait.begin(head, now=start, monotonic=100,
        due=obligation.execute_at, obligation=obligation)
    accepted_at = start + timedelta(seconds=6)
    parked = parked.advance(head=replace(head, database_at=accepted_at),
        now=accepted_at, monotonic=106, obligation=obligation, maximum_clock_skew_seconds=5)
    assert parked is not None
    later = start + timedelta(seconds=7)
    regression = start + timedelta(seconds=4)
    assert parked.advance(
        head=replace(head, database_at=regression if clock == 'database' else later),
        now=regression if clock == 'host' else later,
        monotonic=104 if clock == 'monotonic' else 107,
        obligation=obligation, maximum_clock_skew_seconds=5) is None


@pytest.mark.parametrize(('clock', 'guard'), [
    ('host', 'and now >= self.last_wall'),
    ('database', 'self.last_database <= '),
    ('monotonic', 'and monotonic >= self.last_monotonic'),
])
def test_each_parked_clock_rejects_regression_and_has_its_own_falsifier(monkeypatch, clock, guard):
    _assert_parked_clock_cannot_regress_above_the_initial_anchor(clock)
    source = textwrap.dedent(inspect.getsource(parked_wait.ParkedWait.advance))
    assert source.count(guard) == 1
    definitions = dict(vars(parked_wait))
    exec(source.replace(guard, ''), definitions)
    monkeypatch.setattr(parked_wait.ParkedWait, 'advance', definitions['advance'])
    with pytest.raises(AssertionError):
        _assert_parked_clock_cannot_regress_above_the_initial_anchor(clock)


@pytest.mark.asyncio
@pytest.mark.parametrize('remove_fence_identity', [False, True])
async def test_exact_fence_change_cannot_reuse_bracketed_scheduler_proof(
        parked_database, monkeypatch, remove_fence_identity):
    conn = parked_database
    cfg = config()
    expected = binding(cfg).model_copy(update={'broker': 'alpaca'})
    store.activate(conn, binding=expected, actor='operator', reason='park test')
    store.release_kill(conn, expected_binding=expected, actor='operator', reason='park test')
    runtime = service_for(cfg)
    for _ in range(4):
        prepared = await runtime.tick(conn, now=THURSDAY_BEFORE_OPEN)
    assert prepared.cycle.state is CycleState.WAITING_OPEN
    conn.rollback()  # Drop the committed transition's fixture-only reload.
    if remove_fence_identity:
        source = textwrap.dedent(inspect.getsource(parked_wait.observe))
        guard = 'l.holder_id,l.fence_token,l.control_generation,l.acquired_at'
        assert source.count(guard) == 1
        definitions = dict(vars(parked_wait))
        exec(source.replace(guard, 'l.acquired_at'), definitions)
        monkeypatch.setattr(parked_wait, 'observe', definitions['observe'])
    now = datetime.now(timezone.utc)
    permit = prepared.permit
    before = parked_wait.observe(conn, permit, now=now, maximum_clock_skew_seconds=5)
    # A changed fence with the same holder, generation and acquired_at must
    # invalidate the retained scheduler observation independently of those fields.
    conn.execute('UPDATE sentinel_automation_lease SET fence_token=fence_token+1 WHERE id=1')
    conn.commit()
    changed = permit.model_copy(update={'fence_token': permit.fence_token+1})
    assert parked_wait.observe(conn, permit, now=now, maximum_clock_skew_seconds=5) is None
    after = parked_wait.observe(conn, changed, now=now, maximum_clock_skew_seconds=5)
    assert before is not None and after is not None
    obligation = schedule.for_clock(THURSDAY_BEFORE_OPEN, cfg)
    candidate = parked_wait.ParkedWait.begin(before, now=now, monotonic=100,
        due=now+timedelta(minutes=1), obligation=obligation)
    result = candidate.advance(head=after, now=now, monotonic=100,
        obligation=obligation, maximum_clock_skew_seconds=5)
    if remove_fence_identity:
        assert result is not None, 'the missing guard did not expose permit turnover'
    else:
        assert result is None
