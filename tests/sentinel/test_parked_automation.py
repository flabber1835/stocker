"""A quiescent real PostgreSQL worker skips only the no-action scheduler tick."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import inspect
import textwrap

import psycopg
from psycopg.pq import TransactionStatus
import pytest

from sentinel import operational_schema
from sentinel.automation import parked_wait, schedule, store
from sentinel.automation.model import CycleState, TickAction
from sentinel.feed import store as feed_store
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
@pytest.mark.parametrize('change', ['stable', 'cycle', 'history', 'unknown', 'kill',
                                    'due', 'clock', 'expiry', 'hook', 'hook_clock',
                                    'connection', 'retained_read', 'old_inventory',
                                    'blocked_elsewhere'])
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

    def sample(connection, permit, *, now, maximum_clock_skew_seconds):
        # The canonical schedule fixture has a synthetic host time. The SQL
        # still exercises its real live lease and MVCC witnesses.
        if retained_reads and not independent_reads:
            assert connection is not retained_reads[0] and connection.read_only
            assert retained_reads[0].info.transaction_status == TransactionStatus.INTRANS
            independent_reads.append(connection)
        value = real_observe(connection, permit, now=datetime.now(timezone.utc),
                             maximum_clock_skew_seconds=5)
        return None if value is None else replace(value, database_at=now)

    monkeypatch.setattr(parked_wait, 'observe', sample)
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
            clock=lambda: now, sleep=sleep, control_wake=control_wake,
            park_verified_waits=True, max_ticks=4) == 4
    assert len(hooks) == 4
    assert len(tick_outcomes) == (
        2 if change in {'stable', 'hook', 'retained_read', 'old_inventory'} else 3)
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
    guard = 'and head.versions == self.head.versions'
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
