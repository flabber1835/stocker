from datetime import datetime, timedelta, timezone
import inspect
from types import SimpleNamespace

import pytest

from sentinel import shadow_supervisor as supervisor


@pytest.mark.parametrize(('changed_on', 'opening_seconds', 'expected'), [
    (None, 21600, 14400),
    (None, 7200, 6600),
    (None, 2100, 1500),
    (600, 7200, 600),
    (900, 7200, 900),
])
def test_quiet_deferral_checks_same_subject_and_keeps_original_cap(
        monkeypatch, changed_on, opening_seconds, expected):
    started_at = datetime(2026, 9, 20, 14, tzinfo=timezone.utc)
    elapsed = 40.0
    now = lambda: started_at + timedelta(seconds=elapsed)
    monkeypatch.setattr(supervisor, 'time', SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setattr(supervisor.shadow_budget, 'now', now)
    monkeypatch.setattr(supervisor.calendar, 'latest_closed_session', lambda _: 'closed')
    monkeypatch.setattr(supervisor.calendar, 'next_session', lambda _: 'next')
    opens = started_at + timedelta(seconds=opening_seconds)
    expires = started_at + timedelta(hours=24)
    monkeypatch.setattr(supervisor.calendar, 'session_window', lambda _: (opens, expires))
    before = ('subject', (1, started_at, True), None, None)
    measured = ('subject', (2, now(), True), expires, 'authenticated-projection')
    hint = supervisor._earned_schedule(before, measured, started=0.0, started_at=started_at)
    observations = []

    def wait(**poll):
        nonlocal elapsed
        elapsed = min(poll['deadline'], (poll['close_at']-started_at).total_seconds())

    def observe(*_):
        observations.append(elapsed)
        return ('changed', *measured[1:]) if elapsed == changed_on else measured

    monkeypatch.setattr(supervisor, '_poll_after_worker', wait)
    monkeypatch.setattr(supervisor, '_observe_schedule', observe)
    supervisor._wait_for_next_attempt(dict(deadline=300, close_at=expires, stopping=lambda: False),
        hint, SimpleNamespace(poll_seconds=300, operational_source_only=True))
    assert elapsed == expected
    assert observations[:2] == [300, 600]
    assert all(b-a <= 300 for a, b in zip(observations, observations[1:]))


def test_cold_shadow_schedule_requires_same_inputs_and_fresh_attestation(monkeypatch):
    started_at = datetime(2026, 9, 20, 14, tzinfo=timezone.utc)
    monkeypatch.setattr(supervisor.shadow_budget, 'now', lambda: started_at + timedelta(seconds=40))
    monkeypatch.setattr(supervisor.time, 'monotonic', lambda: 40)
    previous = ('same-inputs', None, None, None)
    measured = ('same-inputs', (2, started_at + timedelta(seconds=20), True),
                started_at + timedelta(hours=1), 'authenticated-projection')

    def earn(after):
        return supervisor._earned_schedule(previous, after, started=0, started_at=started_at)

    assert earn(measured) is not None
    assert earn(('changed-inputs', *measured[1:])) is None
    assert earn((*measured[:2], None, None)) is None
    assert earn((measured[0], (1, started_at - timedelta(seconds=1), True), *measured[2:])) is None


def test_idle_heartbeat_does_not_delay_backup_probe_or_due_work(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(supervisor.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(supervisor.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0]+seconds))
    monkeypatch.setattr(supervisor, 'BUSY_PROBE_SECONDS', 2.0)
    pulses = []
    probes = []

    def completed():
        probes.append(clock[0])
        return False

    supervisor._poll_after_worker(deadline=7.5, close_at=None, stopping=lambda: False,
        heartbeat=lambda: pulses.append(clock[0]), backup_completed=completed)
    assert clock == [7.5]
    assert pulses == [0, 3, 6]
    assert probes == [2, 4, 6]


def test_unchanged_shadow_witness_guard_has_an_executed_falsifier(monkeypatch):
    original = inspect.getsource(supervisor._wait_for_next_attempt)
    guard = 'refreshed != hint.observation or '
    assert original.count(guard) == 1
    altered = {}
    exec(original.replace(guard, ''), vars(supervisor), altered)
    monkeypatch.setattr(supervisor, '_wait_for_next_attempt', altered['_wait_for_next_attempt'])
    with pytest.raises(AssertionError):
        test_quiet_deferral_checks_same_subject_and_keeps_original_cap(
            monkeypatch, changed_on=900, opening_seconds=7200, expected=900)
