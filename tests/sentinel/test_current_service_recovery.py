"""All-hour process ownership and positive order-evidence falsifiers.

The real-session composition is owned by the finite manual registry, not this
complete all-hour CI owner. No runtime or native authority is substituted here.
"""
from __future__ import annotations

import ast
import asyncio
from datetime import datetime, timedelta, timezone
import inspect
import os
from pathlib import Path
import textwrap
import time
from types import SimpleNamespace

import httpx
import pytest

from tests.support.current_service_faults import assert_owned_worker
from tests.support import current_service_faults as worker_fixture


@pytest.mark.parametrize("service", [False, True])
def test_private_broker_proxies_stream_and_close_finite_activity_responses(service):
    from tests.support.current_service_faults import ServiceProxyTransport
    from tests.support.current_workflow_faults import ProxyTransport

    body = ": " + "x" * 94 + "é\r\ndata: {}\r\n\r\n"
    class Provider:
        def __init__(self):
            self.calls = []

        def request(self, method, url, params, *pids):
            self.calls.append((method, params, pids))
            return {"payload": None, "status": 200, "text": body}

    provider = Provider()
    pid = os.getpid()
    transport = (ServiceProxyTransport(provider, worker_pid=pid) if service
                 else ProxyTransport(provider, parent_pid=pid))

    async def consume():
        async with transport.AsyncClient() as client:
            async with client.stream("GET", "http://private.test/v2beta1/events/activities",
                                     params={"until_id": "upper"}, timeout=60.0) as response:
                with pytest.raises(httpx.ResponseNotRead):
                    _ = response.text
                assert [line async for line in response.aiter_lines()] == [
                    ": " + "x" * 94 + "é", "data: {}", ""]
            assert response.is_closed

    asyncio.run(consume())
    assert provider.calls == [("GET", {"until_id": "upper"}, (pid, pid) if service else (pid,))]


def _require_final_order_witness(ordinary_sequences, exact_sequences):
    """Positive canonical evidence is required; its lookup route is incidental."""
    sequences = set(ordinary_sequences) | set(exact_sequences)
    assert sequences, 'final positive order witness is missing from both canonical routes'
    return sequences


@pytest.mark.parametrize('ordinary,exact', [([3], []), ([], [3]), ([3], [4])])
def test_final_order_witness_accepts_either_existing_canonical_route(ordinary, exact):
    assert _require_final_order_witness(ordinary, exact) == set(ordinary) | set(exact)


def test_final_order_witness_refuses_missing_both_routes():
    with pytest.raises(AssertionError, match='missing from both'):
        _require_final_order_witness([], [])


@pytest.mark.parametrize('fails', [False, True])
def test_private_whole_worker_uses_current_service_loop_and_teardown(fails):
    events = []
    stop, connect, control = object(), object(), object()
    async def current_service(factory, **options):
        assert factory is connect and options['stop'] is stop
        assert options['alert_wake'] is None and options['control_wake'] is control
        assert options['sleep'] is asyncio.sleep
        now = options['clock']()
        assert now.utcoffset().total_seconds() == 0
        assert abs((worker_fixture.datetime.now(worker_fixture.timezone.utc)-now).total_seconds()) < 1
        events.append('canonical service')
        if fails:
            raise RuntimeError('current service failed')
        return 3
    runtime = SimpleNamespace(service=SimpleNamespace(run=current_service), connect=connect,
        bounded_control_wake=control,
        run=lambda **_: pytest.fail('retired direct loop must not be entered'),
        _stop_idle_authority_observer=lambda: events.append('observer stopped'))
    if fails:
        with pytest.raises(RuntimeError, match='current service failed'):
            asyncio.run(worker_fixture._run_current_worker(runtime, stop))
    else:
        assert asyncio.run(worker_fixture._run_current_worker(runtime, stop)) == 3
    assert events == ['canonical service', 'observer stopped']


def test_manual_factory_uses_the_same_recovery_composition_as_the_worker():
    from sentinel import automation_recovery, automation_worker
    assert automation_worker.ProductionAutomation is automation_recovery.ProductionAutomation
    source = (Path(__file__).resolve().parents[2]/'tools/current_session_service_recovery.py').read_bytes()
    tree = ast.parse(source)
    campaign = next(node for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and node.name == 'Campaign')
    assert [ast.unparse(node) for node in campaign.bases] == ['WorkerProductionAutomation']
    assert [node.name for node in campaign.body if isinstance(node, ast.FunctionDef)] == ['_broker']
    assert b"monkeypatch.setattr(automation_recovery, 'datetime'" not in source


def test_current_worker_composition_keeps_actual_supervised_callbacks(tmp_path):
    from sentinel.automation import service
    from sentinel.automation.model import AutomationConfig
    from sentinel.automation_resilience import RecoveryAutomationService
    from sentinel.automation_worker import ProductionAutomation
    from sentinel.config import DEFAULT_BASE_URL, SentinelConfig
    runtime = ProductionAutomation(sentinel_config=SentinelConfig(
        database_url='postgresql://unused.invalid/private', alpaca_key='isolated',
        alpaca_secret='no-network', base_url=DEFAULT_BASE_URL, state_dir=tmp_path,
        max_cycles=1, poll_seconds=0), automation_config=AutomationConfig(), holder_id='private-composition-only')
    assert type(runtime.service) is RecoveryAutomationService
    assert runtime.service._invoke.__func__ is service.AutomationService._invoke
    for name in ('refresh', 'prepare', 'recover', 'execute', 'callback_authority'):
        assert getattr(runtime.service, name).__self__ is runtime
    assert runtime.service.before_callback.__self__ is runtime


def test_current_recovery_composition_keeps_retired_run_connection_inert():
    from sentinel.automation_worker import ProductionAutomation
    from sentinel.automation.model import AutomationRefused
    runtime = object.__new__(ProductionAutomation)
    runtime.connect = lambda: pytest.fail('retired entrypoint opened a database connection')
    runtime.service = SimpleNamespace(run=lambda *_args, **_kwargs:
        pytest.fail('retired entrypoint entered the service loop'))
    with pytest.raises(AutomationRefused, match='direct ProductionAutomation.run is retired'):
        asyncio.run(runtime.run(stop=object()))


def test_retired_entrypoint_guard_removal_cannot_pass_the_fixture_contract(monkeypatch):
    from sentinel import automation_runtime
    source = textwrap.dedent(inspect.getsource(automation_runtime.ProductionAutomation.run))
    tree = ast.parse(source)
    refusal = next(node for node in tree.body[0].body if isinstance(node, ast.Raise))
    tree.body[0].body[tree.body[0].body.index(refusal)] = ast.Return(value=ast.Constant(value=0))
    namespace = dict(vars(automation_runtime))
    exec(compile(ast.fix_missing_locations(tree), '<retired-loop-guard-mutant>', 'exec'), namespace)
    monkeypatch.setattr(automation_runtime.ProductionAutomation, 'run', namespace['run'])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_current_recovery_composition_keeps_retired_run_connection_inert()


@pytest.mark.parametrize('when', ['already_exited', 'during_observation'])
def test_owned_worker_exit_fails_progress_observation_without_waiting(tmp_path, when):
    process = SimpleNamespace(exitcode=17 if when == 'already_exited' else None)
    evidence = tmp_path/'worker.json'
    evidence.write_text('{"status":"FAILED","type":"RuntimeError"}')
    worker = {'process': process, 'evidence_path': evidence}
    observations = []
    def progress():
        observations.append('read')
        process.exitcode = 17
        return 'a late durable observation is not a live worker'
    started = time.monotonic()
    with pytest.raises(AssertionError, match='private whole worker exited: exitcode=17'):
        worker_fixture.wait_until(progress, seconds=180, description='unchanged observation budget', worker=worker)
    assert time.monotonic()-started < 1
    assert observations == ([] if when == 'already_exited' else ['read'])


def test_worker_exit_guard_removal_is_detected(tmp_path, monkeypatch):
    monkeypatch.setattr(worker_fixture, '_require_worker_alive', lambda *_: None)
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_owned_worker_exit_fails_progress_observation_without_waiting(tmp_path, 'already_exited')


def _provider_clock_response(tmp_path, monkeypatch):
    from tools import opening_gateway_qualification as wire
    from tests.support.current_workflow_clock import BusinessClock
    actual = datetime.now(timezone.utc)
    virtual = actual+timedelta(days=2)
    clock = BusinessClock(virtual)
    monkeypatch.setattr(wire, 'datetime', clock.datetime)
    provider = worker_fixture.ServiceWorkflowAlpaca(state_path=tmp_path/'clock-provider.json',
        clock=clock, account='GENERATEDCLOCK', cash='50000', assets={},
        window=lambda: (virtual-timedelta(minutes=1), virtual+timedelta(hours=6)))
    before = datetime.now(timezone.utc)
    result = provider.get('https://paper-api.alpaca.markets/v2/clock', {}).payload
    after = datetime.now(timezone.utc)
    timestamp = datetime.fromisoformat(result['timestamp'])
    assert before <= timestamp <= after
    assert timestamp != virtual and result['is_open'] is True
    assert datetime.fromisoformat(result['next_open']) == virtual-timedelta(minutes=1)+timedelta(days=1)
    assert datetime.fromisoformat(result['next_close']) == virtual+timedelta(hours=6)
    return result, virtual


def test_private_provider_clock_timestamp_is_actual_while_calendar_facts_are_generated(tmp_path, monkeypatch):
    _provider_clock_response(tmp_path, monkeypatch)


@pytest.mark.parametrize('skewed', [False, True])
def test_actual_recovery_clock_guard_accepts_fresh_and_refuses_skewed_provider_time(tmp_path, monkeypatch, skewed):
    from sentinel import automation_recovery
    from sentinel.automation.model import AutomationConfig, TransientInfrastructureFailure
    from sentinel.execution.alpaca import AlpacaExecutionBroker
    payload, virtual = _provider_clock_response(tmp_path, monkeypatch)
    assert automation_recovery.datetime is datetime, 'the real host clock must not be replaced'
    if skewed:
        payload['timestamp'] = virtual.isoformat()
    queried, cleanup, posted = [], [], []
    class Cursor:
        def __enter__(self): return self
        def __exit__(self, *_args): pass
        def execute(self, sql): queried.append(sql)
        def fetchone(self): return (datetime.now(timezone.utc),)
    connection = SimpleNamespace(cursor=Cursor, rollback=lambda: cleanup.append('rollback'),
                                 close=lambda: cleanup.append('close'))
    broker = object.__new__(AlpacaExecutionBroker)
    async def get(path):
        assert path == '/v2/clock'
        return payload
    broker._get = get
    runtime = object.__new__(automation_recovery.ProductionAutomation)
    runtime.connect = lambda: connection
    runtime._broker = lambda *_args: broker
    runtime.automation_config = AutomationConfig()
    context = SimpleNamespace(cycle=SimpleNamespace(effective_session=virtual.date()), require_active=lambda: None)
    async def guarded_transport():
        await runtime._require_external_execution_clock(context)
        posted.append('transport would now be eligible')
    if skewed:
        with pytest.raises(TransientInfrastructureFailure, match='independent Alpaca clock disagrees'):
            asyncio.run(guarded_transport())
        assert posted == []
    else:
        asyncio.run(guarded_transport())
        assert posted == ['transport would now be eligible']
    assert queried == ['SELECT clock_timestamp()']
    assert cleanup == ['rollback', 'close']


def test_actual_clock_skew_guard_removal_is_detected(tmp_path, monkeypatch):
    from sentinel import automation_recovery
    source = textwrap.dedent(inspect.getsource(automation_recovery.ProductionAutomation._require_external_execution_clock))
    needle = 'if host_broker > limit or database_broker > limit:'
    assert source.count(needle) == 1
    namespace = dict(vars(automation_recovery))
    exec(source.replace(needle, 'if False:'), namespace)
    monkeypatch.setattr(automation_recovery.ProductionAutomation, '_require_external_execution_clock',
                        namespace['_require_external_execution_clock'])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_actual_recovery_clock_guard_accepts_fresh_and_refuses_skewed_provider_time(tmp_path, monkeypatch, True)


def test_final_order_witness_falsifier_observes_removed_positive_evidence_guard(monkeypatch):
    test_final_order_witness_refuses_missing_both_routes()
    tree = ast.parse(inspect.getsource(_require_final_order_witness))
    function = tree.body[0]
    guards = [node for node in function.body if isinstance(node, ast.Assert)]
    assert len(guards) == 1
    function.body.remove(guards[0])
    namespace = {}
    exec(compile(ast.fix_missing_locations(tree), '<final-order-evidence-mutant>', 'exec'), namespace)
    monkeypatch.setitem(globals(), '_require_final_order_witness', namespace['_require_final_order_witness'])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_final_order_witness_refuses_missing_both_routes()


@pytest.mark.parametrize('changed', [
    {'pid': 1}, {'parent_pid': 1}, {'state': 'Z'}, {'state': 'X'},
    {'start_ticks': 0}, {'start_ticks': 2},
])
def test_private_worker_signal_owner_refuses_mismatched_or_dead_incarnation(changed):
    parent = os.getpid()
    child = parent + 1000000
    material = {'pid': child, 'parent_pid': parent, 'state': 'S', 'start_ticks': 1}
    assert_owned_worker(material, expected_parent_pid=parent, expected_pid=child, expected_start_ticks=1)
    if 'parent_pid' in changed:
        # pytest is PID 1 in the isolated test image. A literal 1 is therefore
        # not necessarily a mismatched parent; derive a different identity.
        changed = {**changed, 'parent_pid': parent + 1}
    with pytest.raises(AssertionError):
        assert_owned_worker({**material, **changed}, expected_parent_pid=parent, expected_pid=child,
            expected_start_ticks=1)


def test_private_worker_signal_owner_refuses_test_process():
    own = os.getpid()
    with pytest.raises(AssertionError):
        assert_owned_worker({'pid': own, 'parent_pid': own, 'state': 'S', 'start_ticks': 1},
            expected_parent_pid=own, expected_pid=own, expected_start_ticks=1)


@pytest.mark.parametrize('boundary,changed', [
    ("identity['parent_pid'] == expected_parent_pid", {'parent_pid': 1}),
    ("identity['start_ticks'] == expected_start_ticks", {'start_ticks': 2}),
])
def test_private_worker_signal_ownership_falsifier_observes_removed_boundary(
        monkeypatch, boundary, changed):
    """The same public refusal assertion must fail with each guard removed.

    Mutate only an in-memory copied function. Never rewrite source or replace
    production process supervision while the composed campaign is running.
    """
    original = assert_owned_worker
    test_private_worker_signal_owner_refuses_mismatched_or_dead_incarnation(changed)
    tree = ast.parse(inspect.getsource(original))
    function = tree.body[0]
    matches = [node for node in function.body if isinstance(node, ast.Assert)
        and ast.unparse(node.test) == boundary]
    assert len(matches) == 1, 'the exact owned-signal boundary must exist'
    function.body.remove(matches[0])
    namespace = {'os': os}
    exec(compile(ast.fix_missing_locations(tree), '<owned-signal-boundary-mutant>', 'exec'), namespace)
    monkeypatch.setitem(globals(), 'assert_owned_worker', namespace['assert_owned_worker'])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_private_worker_signal_owner_refuses_mismatched_or_dead_incarnation(changed)
