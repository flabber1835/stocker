"""The collector wakes for owned work or its independent heartbeat."""
import pytest

from sentinel import execution_collector as collector, local_paper
from sentinel.execution import fill_notifications


@pytest.mark.parametrize(('interval', 'job_elapsed', 'expected_wait'), [
    (30, 0, 5.0),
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
