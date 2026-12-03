"""Composed operational repairs retain native guards and original clocks."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import inspect
import json
import textwrap
from types import SimpleNamespace

import httpx
import pytest

from sentinel.automation import closing_data_notifications as notices, service
from sentinel.automation.model import PreflightPublicationPinUnavailable
from sentinel.execution import account_status
from sentinel.panel import display_dependencies as deps, observer_codec, read_projection
from sentinel.panel import verification_service as verifier
from tests.sentinel.test_dashboard_dependency_handoff import (
    operational, conn, pg, account, basis, completed_reader,
    test_counterproof_refuses_every_unproved_native_change as refuses_native_change,
)
from tests.sentinel.test_paper_account_status import db, issue369_pg, fixture, collect
from tests.sentinel.test_closing_data_notifications import quiet_detail, closing_cycle
from tests.sentinel.test_automation_service_fault_paths import child


@pytest.mark.parametrize('count', [2, 8, 16, 17])
def test_all_valuation_appends_must_exhaust_the_counter(operational, count):
    c, _, _ = operational
    account(c)
    before = basis(c)
    for index in range(count):
        account(c, equity=str(101+index))
    after = basis(c)
    assert deps.valuation_only_advance(c, c.info.dsn, before, after,
        completed_now=datetime.now(timezone.utc)) is (count <= 16)
    c.rollback()


@pytest.mark.parametrize('fault', [None, 'cash', 'flag', 'structural', 'expired', 'negative', 'anchor'])
def test_completed_inflight_work_is_adopted_only_after_independent_current_proof(operational, fault):
    c, _, reader, previous, result = completed_reader(operational)
    initial = previous['PAPER'][0]
    observed = datetime.fromisoformat(initial['observed_at'])
    before = initial['valuation_basis']
    if fault == 'negative':
        result = replace(result, status='fail', paper_alignment=None)
    candidate = {**observer_codec.pack([result], [], observed_at=observed), 'valuation_basis': before}
    reader.answer = (reader.configuration, candidate, None, observed)
    reader.completed = None
    account(c, equity='103')
    account(c, equity='104', buying_power='49' if fault == 'cash' else '50',
        flags={'account_blocked': True} if fault == 'flag' else None)
    if fault == 'structural':
        c.execute('UPDATE sentinel_automation_control SET generation=generation+1 WHERE id=1')
        c.commit()
    if fault == 'anchor':
        c.execute('UPDATE sentinel_broker_account_evidence SET equity=equity WHERE seq=%s',
                  (int(before['account_anchor'][0]),))
        c.commit()
    now = observed+timedelta(seconds=601) if fault == 'expired' else datetime.now(timezone.utc)
    assert verifier._adopt_valuation_answer(c, reader, c.info.dsn, now=now) is (fault is None)
    if fault is None:
        assert reader.answer[0] == read_projection.subject_for(c.info.dsn, True)
        assert reader.answer[1]['observed_at'] == observed
        assert observer_codec.row_from_observation(reader.answer[1]['rows'][0]).valid_until == result.valid_until
    else:
        assert reader.answer[0] == initial['subject_sha256']
    assert 'valuation_basis' not in reader.answer[1]
    c.rollback()


def test_valuation_counter_guard_has_executed_falsifier(operational, monkeypatch):
    code = textwrap.dedent(inspect.getsource(deps._account_advance))
    guard = 'len(appended) != current[1]-prior[1]'
    assert code.count(guard) == 1
    namespace = dict(vars(deps))
    exec(code.replace(guard, 'False'), namespace)
    monkeypatch.setattr(deps, '_account_advance', namespace['_account_advance'])
    with pytest.raises(AssertionError):
        refuses_native_change(operational, monkeypatch, 'mixed')


def test_valuation_chain_bound_has_executed_falsifier(operational, monkeypatch):
    code = textwrap.dedent(inspect.getsource(deps._account_advance))
    guard = 'not 1 <= current[1]-prior[1] <= 16'
    assert code.count(guard) == 1
    namespace = dict(vars(deps))
    exec(code.replace(guard, 'current[1]-prior[1] < 1'), namespace)
    monkeypatch.setattr(deps, '_account_advance', namespace['_account_advance'])
    with pytest.raises(AssertionError):
        test_all_valuation_appends_must_exhaust_the_counter(operational, 17)


def test_collector_owns_one_client_for_two_reads_then_closes_it(db, monkeypatch):
    f = fixture(db, monkeypatch)
    factory = f.reader._http_provider().AsyncClient
    clients = []
    def create(**kwargs):
        client = factory(**kwargs)
        clients.append(client)
        return client
    monkeypatch.setattr(f.reader, '_http_provider', lambda: SimpleNamespace(AsyncClient=create))
    for index in range(2):
        assert collect(db, f)
        assert len(clients) == index+1
        assert all(client.is_closed for client in clients)
        assert clients[-1].timeout.connect == account_status.DEADLINE_SECONDS
    assert f.calls == [('GET', '/v2/account')]*4


def test_collector_cancellation_closes_shared_client_without_publishing(db, monkeypatch):
    f = fixture(db, monkeypatch)
    calls, clients = [], []
    async def handler(request):
        calls.append(request.url.path)
        await asyncio.sleep(30)
    def create(**kwargs):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)
        clients.append(client)
        return client
    monkeypatch.setattr(f.reader, '_http_provider', lambda: SimpleNamespace(AsyncClient=create))
    monkeypatch.setattr(account_status, 'DEADLINE_SECONDS', .02)
    with pytest.raises(TimeoutError):
        collect(db, f)
    assert len(clients) == 1 and clients[0].is_closed
    assert calls == ['/v2/account']
    assert db.execute('SELECT count(*) FROM sentinel_broker_account_evidence').fetchone() == (0,)


@pytest.mark.parametrize('transport,expected', [('connection.connect_tcp.started', 'CONNECT'),
    ('http11.receive_response_headers.started', 'RESPONSE_HEADERS')])
def test_collector_transport_trace_is_bounded_and_drops_private_payloads(db, monkeypatch, transport, expected):
    from sentinel import supervisor_io
    f = fixture(db, monkeypatch)
    events = []
    async def handler(request):
        await request.extensions['trace'](transport, {'host': 'SECRET-host', 'headers': 'SECRET-key'})
        await asyncio.sleep(30)
    monkeypatch.setattr(f.reader, '_http_provider', lambda: SimpleNamespace(AsyncClient=lambda **kw:
        httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw)))
    monkeypatch.setattr(account_status, 'DEADLINE_SECONDS', .02)
    monkeypatch.setattr(supervisor_io, '_pipe_report', lambda text: events.append(text))
    with pytest.raises(TimeoutError):
        collect(db, f)
    assert len(events) == 1 and 'SECRET' not in events[0]
    event = json.loads(events[0])
    assert event['transport_phase'] == expected and event['phase'] == 'FIRST_ACCOUNT'
    assert event['budget_ms'] == 20 and event['deadline_lateness_ms'] >= 0


@pytest.mark.parametrize('proof', [False, True])
def test_owned_publisher_preflight_survives_child_codec_and_shared_notification_rule(monkeypatch, proof):
    _, cycle, _ = closing_cycle()
    deadline = cycle.execution_open_at-timedelta(minutes=1) if proof else None
    async def refused(_):
        raise PreflightPublicationPinUnavailable('native source pin unavailable', publisher_deadline_at=deadline)
    channel = child(monkeypatch, refused)
    with pytest.raises(PreflightPublicationPinUnavailable) as caught:
        service._decode_child_callback(channel.payloads[0])
    assert caught.value.publisher_deadline_at == deadline
    detail = quiet_detail()
    detail['failure_code'] = 'PreflightPublicationPinUnavailable'
    diagnostic = detail['diagnostic']
    diagnostic.update(exception_type='sentinel.automation.model.PreflightPublicationPinUnavailable',
        retry_phase='PREFLIGHT_RECOVER', callback_failure='TRANSIENT_INFRASTRUCTURE')
    diagnostic['closing_data_wait']['publisher_deadline_at'] = deadline.isoformat() if deadline else None
    assert notices.quiet_event(detail, state='RETRY_WAIT') is proof
    if proof:
        damaged = deepcopy(detail)
        damaged['diagnostic']['closing_data_wait']['publisher_deadline_at'] = diagnostic['next_retry_at']
        assert not notices.quiet_event(damaged, state='RETRY_WAIT')
