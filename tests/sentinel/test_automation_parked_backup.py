"""Backup wake and progress handling after the PAPER scheduler releases its lease."""
import asyncio
from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import psycopg
import pytest

from sentinel import backup_retry
from sentinel.automation import parked_wait, service, store
from sentinel.automation.model import BackupProofBusy, CycleRecord, CycleState, LeaderPermit, SessionSchedule
from tests.sentinel.test_automation_service import AFTER_WEDNESDAY_CLOSE, binding, config, service_for


@pytest.fixture
def released_scheduler(monkeypatch):
    cfg = config()
    runtime = service_for(cfg)
    start = AFTER_WEDNESDAY_CLOSE
    previous_close = (start - timedelta(days=1)).replace(hour=20, minute=0)
    opening = start.replace(hour=13, minute=30)
    obligation = SessionSchedule(
        decision_session=previous_close.date(), effective_session=start.date(),
        decision_close_at=previous_close, prepare_at=start - timedelta(minutes=1),
        execution_open_at=opening, execute_at=opening + timedelta(seconds=cfg.execution_delay_seconds),
        execution_close_at=start.replace(hour=20, minute=0),
    )
    monkeypatch.setattr(runtime, '_schedule', lambda _: obligation)
    due = start + timedelta(minutes=2)
    failed_at = start - timedelta(seconds=1)
    cycle = CycleRecord(
        **obligation.model_dump(), **binding(cfg).model_copy(update={'broker': 'alpaca'}).model_dump(),
        cycle_id='private-close-retry', state=CycleState.RETRY_WAIT, control_generation=3,
        historical_state_only=False, attempt_count=1, next_wake_at=due,
        failure_code=BackupProofBusy.__name__, created_at=failed_at, updated_at=failed_at,
        diagnostic={'retry_phase': 'REFRESH', 'exception_type': service._BACKUP_BUSY_EXCEPTION,
                    'latest_failure_at': failed_at.isoformat()},
    )
    permit = LeaderPermit(holder_id=runtime.holder_id, fence_token=7,
                          control_generation=cycle.control_generation, acquired_at=failed_at,
                          expires_at=start + timedelta(seconds=cfg.lease_seconds))
    released = parked_wait.ReleasedWait(permit.holder_id, permit.fence_token + 1,
                                        permit.control_generation, permit.acquired_at, due)
    before = parked_wait.Observation(cycle.cycle_id, start, ('dependency', 2, 3, 4, 7),
                                     authority_checked_at=start)
    after = replace(before, versions=('dependency', 2, 5, 6, 8))
    active = parked_wait.ParkedWait.begin(before, now=start, monotonic=0,
                                         due=due, obligation=obligation)
    db = object()
    stop = asyncio.Event()
    scenario = SimpleNamespace(runtime=runtime, db=db, stop=stop, failed_at=failed_at,
                               elapsed=0, wakes=[], releases=[], progress=[],
                               on_listen=lambda: None, progress_result=lambda: True)

    def clock():
        return start + timedelta(seconds=scenario.elapsed)

    def park(connection, *, permit, due, authority_checked_at, authority_renewal_age):
        assert connection is db and permit.fence_token + 1 == released.fence_token
        assert due == released.due and authority_checked_at == before.authority_checked_at
        assert due <= authority_checked_at + authority_renewal_age
        scenario.releases.append(released)
        return released

    def observe(connection, owner, *, now, maximum_clock_skew_seconds, previous=None):
        assert connection is db and now == clock()
        assert maximum_clock_skew_seconds == cfg.maximum_clock_skew_seconds
        if owner == permit:
            assert not scenario.releases and previous is None
            return before
        assert owner == released and scenario.releases == [released]
        assert (previous is None) == (scenario.elapsed == 0)
        return replace(after, database_at=now)

    def listen(connection):
        assert connection is db and scenario.releases == [released]
        scenario.on_listen()
        return True

    async def wake(connection, signal, delay, *, listening):
        assert connection is db and signal is stop and listening
        assert 0 < delay <= parked_wait.OBSERVATION_SECONDS
        scenario.elapsed += delay
        scenario.wakes.append(scenario.elapsed)

    def progress(connection, *, wait, stopping=False):
        assert connection is db and wait == released
        scenario.progress.append((scenario.elapsed, stopping))
        return scenario.progress_result()

    async def wait():
        return await runtime._wait_without_lease(db, active=active, waiting_cycle=cycle,
                                                 permit=permit, stop=stop, clock=clock)

    monkeypatch.setattr(service, 'time', SimpleNamespace(monotonic=lambda: scenario.elapsed))
    monkeypatch.setattr(store, 'park_lease', park)
    monkeypatch.setattr(store, 'record_parked_progress', progress)
    monkeypatch.setattr(parked_wait, 'observe', observe)
    monkeypatch.setattr(parked_wait, 'listen', listen)
    monkeypatch.setattr(parked_wait, 'wait_for_change', wake)
    scenario.wait = wait
    return scenario


@pytest.mark.parametrize(('materials', 'verified_checks'), [
    pytest.param(('current',), (0,), id='proof-already-complete'),
    pytest.param(('old', 'old', 'new', 'new', 'later'), (0, 12, 24), id='changed-material'),
    pytest.param(('unchanged',) * 6, (0, 30), id='periodic-recheck'),
    pytest.param(('old', None), (0, 6), id='material-unavailable'),
])
def test_released_backup_retry_wakes_on_authenticated_completion(
        released_scheduler, monkeypatch, materials, verified_checks):
    scheduler = released_scheduler
    hints = iter(materials)
    samples = []
    checks = []

    def material(connection):
        assert connection is scheduler.db and len(scheduler.releases) == 1
        samples.append(scheduler.elapsed)
        value = next(hints)
        return None if value is None else (value,)

    def completed(failed_at):
        assert failed_at == scheduler.failed_at
        checks.append(scheduler.elapsed)
        return scheduler.elapsed == verified_checks[-1]

    monkeypatch.setattr(backup_retry, 'completion_material', material)
    monkeypatch.setattr(scheduler.runtime, 'backup_proof_completed', completed)

    assert asyncio.run(scheduler.wait())
    assert checks == list(verified_checks)
    assert samples == [0, *scheduler.wakes]
    assert len(samples) == len(materials)
    assert scheduler.elapsed == verified_checks[-1]
    expected_progress = [(24, False)] if verified_checks[-1] == 30 else []
    assert scheduler.progress == expected_progress


def test_released_progress_is_bounded_and_ends_when_the_owner_changes(released_scheduler):
    scheduler = released_scheduler
    scheduler.progress_result = lambda: len(scheduler.progress) == 1

    assert asyncio.run(scheduler.wait())
    assert scheduler.progress == [(24, False), (48, False)]
    assert scheduler.wakes[-1] == 48
    assert not scheduler.stop.is_set()


@pytest.mark.parametrize('stopping', [False, True], ids=['periodic-progress', 'shutdown-progress'])
@pytest.mark.parametrize('error', [psycopg.errors.ConnectionFailure, psycopg.errors.UndefinedTable])
def test_released_progress_only_suppresses_database_unavailability(released_scheduler, stopping, error):
    scheduler = released_scheduler

    def refuse_progress():
        raise error('parked progress write failed')

    scheduler.progress_result = refuse_progress
    if stopping:
        scheduler.on_listen = scheduler.stop.set
    expectation = (nullcontext() if error is psycopg.errors.ConnectionFailure else
                   pytest.raises(error, match='parked progress write failed'))
    with expectation:
        assert asyncio.run(scheduler.wait())
    assert scheduler.progress == [(0 if stopping else 24, stopping)]
    if stopping:
        assert scheduler.wakes == []
