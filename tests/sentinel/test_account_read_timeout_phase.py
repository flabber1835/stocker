"""Real collector deadlines retain a safe initiating phase before cleanup."""
import asyncio
import json
import inspect

import pytest

from sentinel import supervisor_io
from sentinel.execution import account_status as module
from tests.sentinel.test_operator_monitoring import db, issue369_pg  # noqa: F401
from tests.sentinel.test_paper_account_status import fixture, collect, resting


@pytest.mark.parametrize('blocked,phase', [(1,'FIRST_ACCOUNT'), (2,'SECOND_ACCOUNT')])
def test_deadline_reports_phase_before_cleanup_without_publishing(db, monkeypatch, blocked, phase):
    f = fixture(db, monkeypatch)
    original = f.reader.account_snapshot
    calls = 0
    cleaning = False
    events = []
    async def read():
        nonlocal calls, cleaning
        calls += 1
        if calls != blocked:
            return await original()
        try:
            await asyncio.sleep(30)
        finally:
            cleaning = True
            await asyncio.sleep(.05)
    def report(encoded):
        events.append((json.loads(encoded), cleaning))
        return True
    monkeypatch.setattr(f.reader, 'account_snapshot', read)
    monkeypatch.setattr(module, 'DEADLINE_SECONDS', .02)
    monkeypatch.setattr(supervisor_io, '_pipe_report', report)
    with pytest.raises(TimeoutError):
        collect(db, f)
    assert len(events) == 1
    event, during_cleanup = events[0]
    assert not during_cleanup
    assert event == dict(schema='sentinel.account-read-timeout/1', phase=phase,
                         elapsed_ms=event['elapsed_ms'], budget_ms=20,
                         deadline_lateness_ms=max(0,event['elapsed_ms']-20),
                         transport_phase='CLIENT_SETUP')
    assert type(event['elapsed_ms']) is int and 15 <= event['elapsed_ms'] <= 2000
    assert calls == blocked
    assert db.execute('SELECT count(*) FROM sentinel_broker_account_evidence').fetchone()[0] == 0
    db.rollback()
    monkeypatch.setattr(f.reader, 'account_snapshot', original)
    monkeypatch.setattr(module, 'DEADLINE_SECONDS', 8)
    assert collect(db, f)


@pytest.mark.parametrize('pipe', [False, None, 'raises'])
def test_unavailable_diagnostic_cannot_replace_original_timeout(db, monkeypatch, pipe):
    f = fixture(db, monkeypatch)
    async def read():
        raise TimeoutError('SECRET-provider-body-and-key')
    seen = []
    def report(encoded):
        seen.append(encoded)
        if pipe == 'raises':
            raise OSError('SECRET-pipe-path')
        return pipe
    monkeypatch.setattr(f.reader, 'account_snapshot', read)
    monkeypatch.setattr(supervisor_io, '_pipe_report', report)
    with pytest.raises(TimeoutError, match='SECRET-provider-body-and-key'):
        collect(db, f)
    assert len(seen) == 1 and 'SECRET' not in seen[0]
    assert len(seen[0]) < 384
    assert json.loads(seen[0])['phase'] == 'FIRST_ACCOUNT'
    assert db.execute('SELECT count(*) FROM sentinel_broker_account_evidence').fetchone()[0] == 0


def test_success_cancels_diagnostic_deadline(db, monkeypatch):
    f = fixture(db, monkeypatch)
    seen = []
    monkeypatch.setattr(supervisor_io, '_pipe_report', lambda message: seen.append(message))
    async def run():
        assert await module.collect(db, config=f.config, reader=f.reader)
        await asyncio.sleep(.08)
    monkeypatch.setattr(module, 'DEADLINE_SECONDS', .05)
    asyncio.run(run())
    assert not seen


@pytest.mark.parametrize('phase', ['NATIVE_ORDERS', 'RESERVATION'])
def test_other_native_read_phases_are_attributed_without_changing_commands(db, monkeypatch, phase):
    from sentinel.execution import observed_dollar_hold
    f = fixture(db, monkeypatch)
    async def hanging(*_, **__):
        await asyncio.sleep(30)
    if phase == 'NATIVE_ORDERS':
        resting(db, f)
        monkeypatch.setattr(module, '_native_orders', hanging)
    else:
        monkeypatch.setattr(observed_dollar_hold, 'basket', lambda *_: ['synthetic-member'])
        monkeypatch.setattr(observed_dollar_hold, 'capture', hanging)
    before = db.execute('SELECT client_key,state FROM sentinel_commands ORDER BY client_key').fetchall()
    db.rollback()
    events = []
    monkeypatch.setattr(supervisor_io, '_pipe_report', lambda value: events.append(json.loads(value)))
    monkeypatch.setattr(module, 'DEADLINE_SECONDS', .03)
    with pytest.raises(TimeoutError):
        collect(db, f)
    assert len(events) == 1 and events[0]['phase'] == phase
    assert db.execute('SELECT client_key,state FROM sentinel_commands ORDER BY client_key').fetchall() == before
    assert db.execute('SELECT count(*) FROM sentinel_broker_account_evidence').fetchone()[0] == 0


def test_pre_cleanup_capture_falsifier_is_detected(db, monkeypatch):
    # Keeping only the exception handler loses the phase when cancellation hangs.
    source = inspect.getsource(module.collect)
    needle = 'call_later(DEADLINE_SECONDS, progress.timeout)'
    assert source.count(needle) == 1
    namespace = dict(vars(module))
    exec(source.replace(needle, 'call_later(60, progress.timeout)'), namespace)
    monkeypatch.setattr(module, 'collect', namespace['collect'])
    with pytest.raises(AssertionError):
        test_deadline_reports_phase_before_cleanup_without_publishing(db, monkeypatch, 1, 'FIRST_ACCOUNT')
