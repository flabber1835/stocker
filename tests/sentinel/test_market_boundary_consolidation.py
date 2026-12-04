"""Boundary consolidation keeps transport selection, clocks and sale ownership explicit."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from sentinel import execution_collector as collector
from sentinel.execution import alpaca, executor, fill_notifications
from sentinel.execution.contract import Side
from sentinel.feed import rolling_builder
from sentinel.panel import authority_reader as reader, readiness_handoff as handoff
from tests.sentinel.test_alpaca_boundary_overlay import adapter

NOW = datetime(2026, 11, 27, 18, tzinfo=timezone.utc)  # XNYS early close.


def test_rest_diagnostic_does_not_dispatch_to_sse(monkeypatch):
    broker, http = adapter(routes={'/v2/account/activities/FILL': [dict(
        id='native-fill', order_id='native-order', qty='1', price='12.5',
        transaction_time=NOW.isoformat())]})

    async def refuse_sse(*_):
        pytest.fail('REST diagnostic dispatched to SSE')

    monkeypatch.setattr(broker, '_recent_fills_bounded', refuse_sse)
    fills = asyncio.run(broker.legacy_rest_recent_fills_probe(NOW-timedelta(minutes=1)))
    assert [(f.activity_id, f.quantity, f.price) for f in fills] == [
        ('native-fill', Decimal('1'), Decimal('12.5'))]
    assert [call[1] for call in http.calls] == ['/v2/account/activities/FILL']


def test_rest_dispatch_has_an_executed_falsifier(monkeypatch):
    async def broken(self, since):
        return await self._recent_fills_bounded(since, None)
    monkeypatch.setattr(alpaca.AlpacaExecutionBroker, 'legacy_rest_recent_fills_probe', broken)
    with pytest.raises(pytest.fail.Exception, match='dispatched to SSE'):
        test_rest_diagnostic_does_not_dispatch_to_sse(monkeypatch)


def test_financial_public_fill_reader_still_selects_sse(monkeypatch):
    broker, _ = adapter()
    received = []
    async def sse(since, through):
        received.append((since, through))
        return ('SSE',)
    monkeypatch.setattr(broker, '_recent_fills_bounded', sse)
    assert asyncio.run(broker.recent_fills(NOW)) == ('SSE',)
    assert received[0][0] == NOW and received[0][1].utcoffset() == timedelta(0)


@pytest.mark.parametrize('queued,seconds', [(True, 600), (False, 300)])
def test_attempt_budget_is_typed_and_retry_never_renews_clocks(queued, seconds):
    original = reader._admit_budget('a'*64, 10, NOW, queued=queued)
    assert original.deadline_at == NOW+timedelta(seconds=seconds)
    assert original.queue_clock == 310
    yielded = replace(original, work_remaining=17)
    retry = reader._admit_budget('b'*64, 1000, NOW+timedelta(hours=1),
                                 queued=queued, predecessor=yielded)
    assert retry.attempt_id != original.attempt_id and retry.subject == 'b'*64
    assert (retry.queue_clock, retry.queue_at, retry.deadline_clock, retry.deadline_at,
            retry.work_remaining) == (yielded.queue_clock, yielded.queue_at,
                yielded.deadline_clock, yielded.deadline_at, 17)


def test_due_priority_rechecks_after_slow_account_and_keeps_single_job():
    jobs = [(kind, True, 30, 30) for kind in ('ACCOUNT', 'FILL', 'ISSUER')]
    due = dict(ACCOUNT=0, FILL=5, ISSUER=10)
    assert collector._due_collection(jobs, due, 0, set())[0] == 'ACCOUNT'
    assert collector._due_collection(jobs, due, 30, {'ACCOUNT'})[0] == 'FILL'
    assert collector._due_collection(jobs, due, 30, {'ACCOUNT', 'FILL'})[0] == 'ISSUER'
    assert collector._due_collection(jobs, due, 30, set(due)) is None
    due = dict.fromkeys(due, float('-inf'))
    assert collector._due_collection(jobs, due, 0, set())[0] == 'FILL'


def test_restarted_sale_barrier_keeps_observed_but_unadopted_sale():
    def order(key, side=Side.SELL, working=True):
        return SimpleNamespace(client_key=key, side=side, is_working=working)
    observation = SimpleNamespace(orders=[order('observed'), order('adopted'),
        order('done', working=False), order('buy', Side.BUY), order(None)])
    barrier = executor._reduction_barrier(observation, [order('adopted'), order('journaled')])
    assert barrier.required_keys == frozenset({'observed', 'adopted', 'journaled'})
    assert barrier.unresolved_keys == ('observed',)


def test_coverage_and_receipt_index_keep_exact_quantity_and_duplicate_provenance():
    receipts = [dict(client_key='a', fill_key='first', quantity='0.1'),
                dict(client_key='a', fill_key='second', quantity='0.2'),
                dict(client_key='b', fill_key='first', quantity='1')]
    covered = fill_notifications._coverage(iter(receipts))
    assert covered['a'] == Decimal('0.3') and covered['b'] == 1
    assert fill_notifications._receipts_by_fill(iter(receipts)) == {
        'first': [receipts[0], receipts[2]], 'second': [receipts[1]]}


@pytest.mark.parametrize('field,kind', [
    (None, handoff.ProgressKind.VERIFICATION),
    ('checkpoint_sha256', handoff.ProgressKind.CANDIDATE),
    ('admission_publication_at', handoff.ProgressKind.ADMISSION),
    ('verification_publication_at', handoff.ProgressKind.VERIFIER_ROLLOVER),
    ('deferred_attempt_at', handoff.ProgressKind.DEFERRED)])
def test_progress_classification_preserves_original_wire_shape(field, kind):
    value = dict(schema='sentinel.readiness-handoff-progress/1', publication_version=1,
        session='2026-11-27', subject_sha256='a'*64, attempt_id='b'*32,
        observed_at=NOW, deadline=NOW+timedelta(seconds=30))
    if field:
        value[field] = 'c'*64 if field == 'checkpoint_sha256' else NOW
    progress = handoff.Progress.model_validate(value)
    assert progress.kind is kind
    assert 'kind' not in progress.model_dump(by_alias=True)
    assert progress.observed_at == NOW and progress.deadline == value['deadline']


def test_session_inventory_refuses_before_unbounded_payload_traversal():
    responses = iter([[], [(NOW.date(),)]*10001])
    def execute(*_):
        return SimpleNamespace(fetchall=lambda: next(responses))
    from sentinel.feed.acquisition_parts import PartCorrupt
    with pytest.raises(PartCorrupt, match='session inventory exceeds'):
        list(rolling_builder._alpaca_rows(SimpleNamespace(execute=execute),
                                         SimpleNamespace(job_id='bounded')))


def test_session_inventory_bound_has_an_executed_falsifier(monkeypatch):
    import inspect
    code = inspect.getsource(rolling_builder._alpaca_rows)
    assert code.count('len(sessions) > 10000') == 1
    namespace = dict(vars(rolling_builder))
    exec(code.replace('len(sessions) > 10000', 'False'), namespace)
    monkeypatch.setattr(rolling_builder, '_alpaca_rows', namespace['_alpaca_rows'])
    with pytest.raises((AttributeError, StopIteration, RuntimeError)):
        test_session_inventory_refuses_before_unbounded_payload_traversal()
