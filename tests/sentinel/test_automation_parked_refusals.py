"""Ownership at the scheduler's lease-free wait boundary."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from sentinel.automation import parked_wait, store
from sentinel.automation.model import (
    AutomationConfig, CycleState, LeaderPermit, TickAction, TickResult,
    TransientInfrastructureFailure,
)
from sentinel.automation.service import AutomationService


def _lease_version(owner):
    return owner.holder_id, owner.fence_token, owner.control_generation, owner.acquired_at


@pytest.fixture
def candidate(monkeypatch):
    now = datetime(2026, 12, 7, tzinfo=timezone.utc)
    config = AutomationConfig()
    permit = LeaderPermit(holder_id='worker', fence_token=4, control_generation=1,
                          acquired_at=now, expires_at=now + timedelta(seconds=config.lease_seconds))
    due = now + timedelta(hours=1)
    cycle = SimpleNamespace(cycle_id='opening', state=CycleState.WAITING_OPEN, broker='alpaca',
        control_generation=permit.control_generation, prepare_at=now, next_wake_at=None,
        execute_at=due, execution_close_at=due + timedelta(hours=6))
    callback = Mock(side_effect=AssertionError('unexpected financial callback'))
    scheduler = AutomationService(config=config, holder_id=permit.holder_id,
        refresh=callback, prepare=callback, recover=callback, execute=callback)
    obligation = object()
    monkeypatch.setattr(scheduler, '_schedule', lambda _: obligation)
    head = parked_wait.Observation(cycle.cycle_id, now, ('control', *_lease_version(permit)),
                                   authority_checked_at=now)
    active = parked_wait.ParkedWait.begin(head, now=now, monotonic=0, due=due,
                                         obligation=obligation)
    return SimpleNamespace(now=now, permit=permit, cycle=cycle, scheduler=scheduler,
                           head=head, active=active, stop=asyncio.Event(), conn=Mock())


@pytest.mark.asyncio
@pytest.mark.parametrize(('refusal', 'reads_control'), [
    ('superseded', False), ('closing publisher', False), ('boundary', False), ('absent PASS', True), ('future PASS', True),
    ('busy helper', True), ('stop during cleanup', True), ('store rejected', True),
])
async def test_unsafe_handoff_never_enters_lease_free_wait(candidate, monkeypatch, refusal, reads_control):
    case = candidate
    observe = Mock(return_value=case.head)
    park = Mock(return_value=None)
    listen = Mock(side_effect=AssertionError('handoff unexpectedly started a released wait'))
    monkeypatch.setattr(parked_wait, 'observe', observe)
    monkeypatch.setattr(parked_wait, 'listen', listen)
    monkeypatch.setattr(store, 'park_lease', park)

    if refusal == 'superseded':
        case.cycle.state = CycleState.SUPERSEDED
    elif refusal == 'closing publisher':
        case.cycle.state = CycleState.RETRY_WAIT
        case.cycle.diagnostic = {'retry_phase': 'REFRESH', 'callback_failure': 'SOURCE_DATA_PENDING'}
    elif refusal == 'boundary':
        case.cycle.execute_at = case.now + parked_wait.PREWARM_LEAD
    elif refusal == 'absent PASS':
        observe.return_value = replace(case.head, authority_checked_at=None)
    elif refusal == 'future PASS':
        observe.return_value = replace(case.head, authority_checked_at=case.now + timedelta(seconds=1))
    elif refusal == 'busy helper':
        case.scheduler.before_park = Mock(side_effect=TransientInfrastructureFailure('busy helper'))
    elif refusal == 'stop during cleanup':
        def finish_cleanup():
            case.stop.set()
            return True

        case.scheduler.before_park = finish_cleanup

    assert not await case.scheduler._wait_without_lease(case.conn, active=case.active,
        waiting_cycle=case.cycle, permit=case.permit, stop=case.stop, clock=lambda: case.now)
    if reads_control:
        observe.assert_called_once_with(case.conn, case.permit, now=case.now,
            maximum_clock_skew_seconds=case.scheduler.config.maximum_clock_skew_seconds)
    else:
        observe.assert_not_called()
    if refusal == 'store rejected':
        assert park.call_count == 1 and park.call_args.kwargs['permit'] is case.permit
    else:
        park.assert_not_called()
    listen.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('wake', ['control changed after release', 'deadline before first poll', 'writer busy'])
async def test_early_released_wait_exit_reacquires_through_normal_tick(candidate, monkeypatch, wake):
    case = candidate
    now = case.now
    owner = case.permit
    ticks = []
    released = []
    delays = []

    async def tick(_connection, *, _idle_pulse, **_):
        nonlocal owner
        if released:
            assert owner is None and _idle_pulse is None
            if wake == 'writer busy' and None not in ticks:
                ticks.append(None)
                return TickResult(action=TickAction.WAITING, reason='canonical writer lock is busy')
            owner = case.permit.model_copy(update={'fence_token': released[0].fence_token + 1})
        ticks.append(owner.fence_token)
        return TickResult.model_construct(action=TickAction.WAITING, permit=owner, cycle=case.cycle)

    def heartbeat(_connection, *, permit, **_):
        assert permit is owner, 'ordinary progress attempted to renew the surrendered fence'
        return owner

    def release(_connection, *, permit, due, **_):
        nonlocal owner
        assert permit is owner and not released
        wait = parked_wait.ReleasedWait(permit.holder_id, permit.fence_token + 1,
                                        permit.control_generation, permit.acquired_at, due)
        owner = None
        released.append(wait)
        return wait

    def observe(_connection, permit, **_):
        nonlocal now
        if isinstance(permit, parked_wait.ReleasedWait):
            assert permit is released[0] and owner is None
            if wake == 'deadline before first poll':
                now = permit.due
                control = 'control'
            else:
                control = 'verified control changed'
            return replace(case.head, versions=(control, *_lease_version(permit)))
        assert permit is owner
        return case.head

    async def sleep(delay):
        delays.append(delay)

    wait_for_change = AsyncMock(side_effect=AssertionError('expired or changed proof entered the wait'))
    monkeypatch.setattr(parked_wait, 'STARTUP_ACTIVE_SECONDS', 0)
    monkeypatch.setattr(parked_wait, 'observe', observe)
    monkeypatch.setattr(parked_wait, 'observe_after_tick', lambda *_, **__: case.head)
    monkeypatch.setattr(parked_wait, 'listen', lambda _: False)
    monkeypatch.setattr(parked_wait, 'wait_for_change', wait_for_change)
    monkeypatch.setattr(store, 'park_lease', release)
    register = Mock()
    monkeypatch.setattr(store, 'register_instance', register)
    monkeypatch.setattr(store, 'heartbeat_lease', heartbeat)
    monkeypatch.setattr(case.scheduler, 'tick', tick)

    busy = wake == 'writer busy'
    total = 4 if busy else 3
    assert await case.scheduler.run(lambda: case.conn, stop=case.stop, clock=lambda: now,
        sleep=sleep, park_verified_waits=True, release_verified_lease=True, max_ticks=total) == total
    token = case.permit.fence_token
    assert ticks == [token, token, *([None] if busy else []), token + 2]
    interval = case.scheduler.config.heartbeat_seconds
    assert len(released) == 1 and delays == ([interval, 0, interval] if busy else [interval, 0])
    standby = [call for call in register.call_args_list if call.kwargs['state'] == 'STANDBY']
    assert len(standby) == int(busy)
    wait_for_change.assert_not_awaited()
