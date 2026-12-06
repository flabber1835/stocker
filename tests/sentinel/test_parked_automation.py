"""A quiescent real PostgreSQL worker skips only the no-action scheduler tick."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import inspect
import textwrap

import pytest

from sentinel import operational_ddl_epoch
from sentinel.automation import parked_wait, store
from sentinel.automation.model import CycleState, TickAction
from sentinel.feed import store as feed_store
from sentinel.panel import operational_schema
from tests.sentinel.test_automation_service import (
    THURSDAY_BEFORE_OPEN, binding, config, conn, execution_success, pg, service_for,
)


@pytest.fixture
def parked_database(conn):
    operational_schema.install(conn)
    operational_ddl_epoch.install(conn)
    conn.commit()
    try:
        yield conn
    finally:
        conn.rollback()
        conn.execute('DROP EVENT TRIGGER IF EXISTS sentinel_operational_evidence_ddl_changed')
        conn.execute('DROP FUNCTION sentinel_operational_evidence_ddl_changed()')
        conn.execute('DROP TABLE sentinel_operational_ddl_epoch')
        conn.execute('DROP FUNCTION sentinel_operational_ddl_epoch_guard()')
        for name in operational_schema.extension_functions:
            conn.execute(f'DROP FUNCTION public.{name}() CASCADE')
        conn.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['stable', 'cycle', 'history', 'unknown', 'kill',
                                    'due', 'clock', 'expiry'])
async def test_parked_worker_keeps_control_and_resumes_for_real_work(
        parked_database, pg, monkeypatch, change):
    conn = parked_database
    cfg = config()
    expected = binding(cfg).model_copy(update={'broker': 'alpaca'})
    store.activate(conn, binding=expected, actor='operator', reason='park test')
    store.release_kill(conn, expected_binding=expected, actor='operator', reason='park test')
    transported = []

    def execute(context):
        transported.append(context.cycle.cycle_id)
        return execution_success(context)

    runtime = service_for(cfg, execute=execute)
    now = THURSDAY_BEFORE_OPEN
    for _ in range(4):
        prepared = await runtime.tick(conn, now=now)
    assert prepared.cycle.state is CycleState.WAITING_OPEN
    cycle_id = prepared.cycle.cycle_id
    real_observe = parked_wait.observe
    actual = real_observe(conn, prepared.permit, now=datetime.now(timezone.utc),
                          maximum_clock_skew_seconds=5)
    assert actual is not None and actual.cycle_id == cycle_id

    def sample(connection, permit, *, now, maximum_clock_skew_seconds):
        # The canonical schedule fixture has a historical host time. The SQL
        # still exercises its real live lease and MVCC witnesses.
        value = real_observe(connection, permit, now=datetime.now(timezone.utc),
                             maximum_clock_skew_seconds=5)
        return None if value is None else replace(value, database_at=now)

    monkeypatch.setattr(parked_wait, 'observe', sample)
    monkeypatch.setattr(runtime, '_assert_clock_skew', lambda **kwargs: kwargs['now'])
    real_tick = runtime.tick
    tick_outcomes = []
    progress = []
    hooks = []

    async def tick(connection, **kwargs):
        result = await real_tick(connection, **kwargs)
        tick_outcomes.append(result.action)
        return result

    real_heartbeat = store.heartbeat_lease

    def pulse(connection, **kwargs):
        result = real_heartbeat(connection, **kwargs)
        progress.append(result.fence_token)
        return result

    async def control_wake(connection):
        hooks.append(len(progress))

    async def sleep(seconds):
        nonlocal now
        assert seconds >= 0
        if len(hooks) != 3:
            return
        assert len(tick_outcomes) == 2, 'third wake did not park'
        assert hooks[2] - hooks[1] == 2, 'parked iteration performed an extra pre-hook pulse'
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
        conn.commit()

    monkeypatch.setattr(runtime, 'tick', tick)
    monkeypatch.setattr(store, 'heartbeat_lease', pulse)
    assert await runtime.run(lambda: feed_store.connect(pg.sync_dsn), stop=asyncio.Event(),
            clock=lambda: now, sleep=sleep, control_wake=control_wake,
            park_verified_waits=True, max_ticks=4) == 4
    assert len(hooks) == 4
    assert len(tick_outcomes) == (2 if change == 'stable' else 3)
    if change == 'kill':
        assert tick_outcomes[-1] is TickAction.INERT
    assert transported == ([cycle_id] if change == 'due' else [])
    assert set(progress) == {prepared.permit.fence_token}


@pytest.mark.asyncio
async def test_native_cycle_version_guard_has_executed_falsifier(parked_database, pg, monkeypatch):
    source = textwrap.dedent(inspect.getsource(parked_wait.ParkedWait.current))
    guard = 'and head.versions == self.head.versions'
    assert source.count(guard) == 1
    definitions = dict(vars(parked_wait))
    exec(source.replace(guard, ''), definitions)
    monkeypatch.setattr(parked_wait.ParkedWait, 'current', definitions['current'])
    with pytest.raises(AssertionError):
        await test_parked_worker_keeps_control_and_resumes_for_real_work(
            parked_database, pg, monkeypatch, 'cycle')
