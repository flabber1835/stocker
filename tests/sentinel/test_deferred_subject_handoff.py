"""A foreground yield cannot turn a valid continuation into an expired queue."""
from datetime import timedelta
import inspect
from types import SimpleNamespace

import pytest

from sentinel import snapshot_scan_admission as gate
from sentinel.panel import authority_reader, model, observer_failure, verification_service as service
from tests.sentinel.test_observer_failure_diagnostics import NOW, positive
from tests.sentinel.test_verifier_foreground_yield import wait_until


def deferred_change(*, spent=260):
    tick = [0]
    key = ['a'*64]
    allowed = [True]
    calls = []
    def run(_function, _database, _paper, subject, *, timeout, **_kwargs):
        calls.append((subject, timeout))
        if len(calls) == 1:
            tick[0] += spent
            return observer_failure.classify(gate.DiscretionaryScanDeferred(
                'foreground writer')).model_dump(mode='json', by_alias=True)
        return positive(NOW+timedelta(seconds=tick[0]))
    reader = authority_reader.Reader(
        runner=run, clock=lambda:tick[0], wall_clock=lambda:NOW+timedelta(seconds=tick[0]),
        execution_slot=service._ObserverSlot(), evidence_reader=lambda *_:key[0],
        work_allowed=lambda:allowed[0], retain_failed_attempt=True)
    reader.read('private', include_paper=False)
    wait_until(lambda:reader.attempt_state()['outcome']=='DEFERRED')
    initial = reader.attempt_state()
    assert reader.queue_deadline_clock == 300 and reader.attempt_deadline_clock == 600
    assert reader.work_remaining == 300-spent and not reader.execution_slot.busy()
    tick[0] = 340
    key[0] = 'b'*64
    reader.read('private', include_paper=False)
    wait_until(lambda:reader.pending is None)
    assert reader.answer[2].code == 'SUBJECT_CHANGED'
    assert len(calls) == 1
    return SimpleNamespace(reader=reader, tick=tick, key=key, allowed=allowed,
                           calls=calls, initial=initial)


@pytest.mark.parametrize('spent', [0, 260, 299])
def test_deferred_changed_subject_keeps_remaining_work_and_original_total_boundary(spent):
    case = deferred_change(spent=spent)
    case.reader.read('private', include_paper=False)
    wait_until(lambda:case.reader.pending is None)
    rows = case.reader.read('private', include_paper=False, allow_start=False)[0]
    assert case.calls == [('a'*64, 300), ('b'*64, min(300-spent, 260))]
    state = case.reader.attempt_state()
    assert state['outcome'] == 'VERIFIED' and state['subject_sha256'] == 'b'*64
    assert state['attempt_id'] != case.initial['attempt_id']
    assert state['deadline'] == case.initial['deadline']
    assert state['supersession_deadline'] is None  # successful current proof ends the chain
    assert case.reader.queue_deadline_clock == case.reader.attempt_deadline_clock == 600
    assert case.reader.pending_failed_attempt() is None
    assert case.reader.failure_diagnostic is None and all(row.status == model.OK for row in rows)


@pytest.mark.parametrize('fault', ['none', 'total_expired', 'owner_lost', 'clock_regressed'])
def test_deferred_successor_queue_keeps_its_public_boundary_and_rechecks_admission(fault, monkeypatch):
    monkeypatch.setenv('SENTINEL_PUBLICATION_RECEIPT_KEY', 'private-deferred-handoff-'*3)
    case = deferred_change()
    slot = case.reader.execution_slot
    assert slot.acquire(timeout=1)
    try:
        pending = case.reader.read('private', include_paper=False)
        assert case.reader.work_started is None and case.reader.work_remaining == 40
        assert case.reader.attempt_deadline == NOW+timedelta(seconds=600)
        assert pending[0][0].valid_until == NOW+timedelta(seconds=600)
        envelope, signature = service.snapshot(case.reader, pending, scope='SHADOW',
                                               now=NOW+timedelta(seconds=340))
        assert signature and envelope['valid_until'] == (NOW+timedelta(seconds=600)).isoformat()
        if fault == 'total_expired':case.tick[0] = 600
        elif fault == 'owner_lost':case.allowed[0] = False
        elif fault == 'clock_regressed':case.tick[0] = 339
    finally:
        slot.release()
        wait_until(lambda:case.reader.pending is None)
    if fault == 'none':
        assert case.calls == [('a'*64, 300), ('b'*64, 40)]
    else:
        assert case.calls == [('a'*64, 300)]
        assert case.reader.answer[2].outcome == 'FAILED'


def replace_read_allocated(monkeypatch, old, new):
    import textwrap
    source = textwrap.dedent(inspect.getsource(authority_reader.Reader._read_allocated))
    assert source.count(old) == 1
    namespace = dict(vars(authority_reader))
    exec(source.replace(old, new), namespace)
    monkeypatch.setattr(authority_reader.Reader, '_read_allocated', namespace['_read_allocated'])


def test_lost_deferred_continuation_permission_has_executed_falsifier(monkeypatch):
    replace_read_allocated(monkeypatch,
        'self.attempt_deadline_clock if resumed else self.queue_deadline_clock,',
        'self.queue_deadline_clock,')
    with pytest.raises(AssertionError):
        test_deferred_changed_subject_keeps_remaining_work_and_original_total_boundary(260)


def test_replenished_deferred_work_has_executed_falsifier(monkeypatch):
    replace_read_allocated(monkeypatch, 'work_remaining=self.work_remaining)',
                          'work_remaining=DEADLINE_SECONDS)')
    with pytest.raises(AssertionError):
        test_deferred_changed_subject_keeps_remaining_work_and_original_total_boundary(260)


def test_repeated_deferred_subject_changes_do_not_replenish_any_budget():
    case = deferred_change()
    slot = case.reader.execution_slot
    for number, tick in enumerate((400, 500, 590), 1):
        assert slot.acquire(timeout=1)
        try:
            case.reader.read('private', include_paper=False)
            assert case.reader.queue_deadline_clock == case.reader.attempt_deadline_clock == 600
            assert case.reader.work_remaining == 40 and case.reader.supersession_at == NOW
            case.tick[0] = tick
            case.key[0] = f'{number:064x}'
        finally:
            slot.release()
            wait_until(lambda:case.reader.pending is None)
        assert case.reader.answer[2].code == 'SUBJECT_CHANGED'
        assert case.calls == [('a'*64, 300)]
    case.reader.read('private', include_paper=False)
    wait_until(lambda:case.reader.pending is None)
    case.reader.read('private', include_paper=False, allow_start=False)
    assert case.calls == [('a'*64, 300), (case.key[0], 10)]
    assert case.reader.attempt_state()['deadline'] == case.initial['deadline']
    assert case.reader.attempt_state()['outcome'] == 'VERIFIED'
