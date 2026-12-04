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


def test_both_spawned_authority_observers_receive_latest_generated_inputs(monkeypatch):
    from functools import partial
    import pickle
    from sentinel import automation_runtime, supervisor_io
    from sentinel.automation import idle_authority
    from tests.support.current_workflow_clock import BusinessClock
    from tools import current_session_service_recovery as scenario

    constructed, supervised = [], []
    marker = object()
    def original_observer(function, *args):
        constructed.append((function, args))
        return marker
    def original_run(function, *args, **kwargs):
        supervised.append((function, args, kwargs))
        return marker
    monkeypatch.setattr(idle_authority, 'IdleAuthorityObserver', original_observer)
    monkeypatch.setattr(supervisor_io, 'run', original_run)
    clock = BusinessClock(datetime(2026, 12, 3, 14, 29, tzinfo=timezone.utc))
    roots = Path('/private/generated-public-roots.json')
    scenario._install_spawned_observer_inputs(monkeypatch, roots_file=roots, clock=clock)
    clock.instant += timedelta(minutes=2)
    original_args = (object(), object(), object())
    assert idle_authority.IdleAuthorityObserver(
        automation_runtime._observe_idle_control_authority, *original_args) is marker
    function, args = constructed.pop()
    assert isinstance(function, partial), 'idle observer missing generated input handoff'
    assert function.func is scenario._observe_idle_with_generated_authority_inputs
    assert function.args == (roots, clock.now()) and args == original_args
    # Only the explicit portable inputs cross spawn, not BusinessClock's local class.
    unpickled = pickle.loads(pickle.dumps(function))
    assert unpickled.func is function.func and unpickled.args == function.args
    assert supervisor_io.run(automation_runtime._observe_callback_authority, *original_args,
        start_method='spawn', timeout=2) is marker
    callback, args, options = supervised.pop()
    assert callback.func is scenario._observe_with_generated_authority_inputs
    assert callback.args == (roots, clock.now()) and args == original_args
    assert options == {'start_method': 'spawn', 'timeout': 2}
    unrelated = lambda: None
    assert idle_authority.IdleAuthorityObserver(unrelated, *original_args) is marker
    assert constructed.pop() == (unrelated, original_args)


@pytest.mark.parametrize('observer', ['callback', 'idle'])
@pytest.mark.parametrize('case', ['valid', 'invalid_roots', 'expired'])
def test_generated_observer_inputs_preserve_real_root_and_expiry_validation(tmp_path, monkeypatch, observer, case):
    import base64
    from sentinel import authority, automation_recovery, automation_runtime
    from sentinel.authority import validation
    from tests.sentinel.test_signed_authority import KEY_ID, NOW, PUBLIC, claims, signed
    from tools import current_session_service_recovery as scenario

    roots = tmp_path/'generated-public-roots.json'
    roots.write_bytes(authority.canonical_json_bytes(dict(
        schema='sentinel.ed25519_trust_roots/1', roots=[dict(
            key_id=KEY_ID, algorithm='Ed25519', public_key=base64.urlsafe_b64encode(PUBLIC).rstrip(b'=').decode(),
            status='ACTIVE', not_before='2020-01-01T00:00:00Z', not_after='2030-01-01T00:00:00Z')])) + b'\n')
    if case == 'invalid_roots':
        roots.write_text('{}')
    instant = NOW + timedelta(days=10 if case == 'expired' else 0)
    certificate = signed(claims())
    original_roots = validation.load_trust_roots
    original_clock = automation_runtime.datetime
    passed = []
    arguments = (object(), object(), object(), object(), object())
    def actual_validator(*args):
        assert args == arguments
        assert automation_recovery.datetime is datetime, 'real recovery host time was replaced'
        assert automation_runtime.datetime.now(timezone.utc) == instant
        passed.append(True)
        return validation.verify_signed_certificate(certificate)
    target = ('_observe_callback_authority' if observer == 'callback' else '_observe_idle_control_authority')
    monkeypatch.setattr(automation_runtime, target, actual_validator)
    wrapper = (scenario._observe_with_generated_authority_inputs if observer == 'callback'
               else scenario._observe_idle_with_generated_authority_inputs)
    if case == 'valid':
        assert wrapper(roots, instant, *arguments).key_id == KEY_ID
    else:
        with pytest.raises(authority.AuthorityRefused, match='expired' if case == 'expired' else None):
            wrapper(roots, instant, *arguments)
    assert passed == [True]
    assert validation.load_trust_roots is original_roots and automation_runtime.datetime is original_clock
    assert automation_recovery.datetime is datetime


def test_removed_idle_observer_input_handoff_is_detected(monkeypatch):
    from tools import current_session_service_recovery as scenario
    source = inspect.getsource(scenario._install_spawned_observer_inputs)
    needle = "monkeypatch.setattr(idle_authority, 'IdleAuthorityObserver', idle_observer)"
    assert source.count(needle) == 1
    namespace = dict(vars(scenario))
    exec(source.replace(needle, 'pass'), namespace)
    monkeypatch.setattr(scenario, '_install_spawned_observer_inputs', namespace['_install_spawned_observer_inputs'])
    with pytest.raises(AssertionError, match='idle observer missing generated input handoff'):
        test_both_spawned_authority_observers_receive_latest_generated_inputs(monkeypatch)


@pytest.mark.parametrize('available', [False, True])
def test_private_failure_diagnostic_is_bounded_and_preserves_original_failure(monkeypatch, capsys, available):
    from contextlib import nullcontext
    from tools import current_session_service_recovery as scenario
    queries = []
    def rollback():
        if not available:
            raise OSError('private diagnostic connection lost')
    def execute(sql):
        queries.append(sql)
        return SimpleNamespace(fetchone=lambda: ('CONTROL',), fetchall=lambda: [('SCHEDULING',)])
    conn = SimpleNamespace(rollback=rollback, transaction=nullcontext, execute=execute)
    primary = RuntimeError('original scenario failure')
    with pytest.raises(RuntimeError) as found:
        with scenario._retain_private_scheduling_failure(conn):
            raise primary
    assert found.value is primary
    diagnostic = capsys.readouterr().out
    assert diagnostic.startswith('PRIVATE_SERVICE_SCHEDULING_FAILURE=')
    if available:
        assert len(queries) == 5
        assert queries[:2] == ["SET LOCAL statement_timeout='1000ms'", "SET LOCAL lock_timeout='250ms'"]
        assert any('LIMIT 3' in sql for sql in queries) and any('LIMIT 4' in sql for sql in queries)
        assert all('sentinel_commands' not in sql and 'sentinel_fills' not in sql for sql in queries)
    else:
        assert not queries and 'OSError' in diagnostic


def test_private_issuer_default_expiry_and_explicit_aware_normalization():
    from tests.support.current_workflow_authority import _authority_instants
    zone = timezone(timedelta(hours=-8))
    provided = datetime(2026, 12, 3, 1, 2, 3, 987654, tzinfo=zone)
    issued, expires = _authority_instants(provided, None)
    assert issued == provided.astimezone(timezone.utc).replace(microsecond=0)
    assert expires == issued + timedelta(days=1)
    explicit = provided + timedelta(days=4)
    assert _authority_instants(provided, explicit) == (
        issued, explicit.astimezone(timezone.utc).replace(microsecond=0))
    with pytest.raises(ValueError, match='clock must be timezone-aware'):
        _authority_instants(provided.replace(tzinfo=None), None)
    with pytest.raises(ValueError, match='expiry must be timezone-aware'):
        _authority_instants(provided, explicit.replace(tzinfo=None))


@pytest.mark.parametrize('actual,financial', [
    ('2026-12-03T01:00:00+00:00', '2026-12-03T14:25:00+00:00'),
    ('2026-12-04T23:00:00+00:00', '2026-12-07T14:25:00+00:00'),
    ('2026-12-24T19:00:00+00:00', '2026-12-28T14:25:00+00:00'),
])
def test_private_lifecycle_uses_actual_database_time_and_covers_future_market(actual, financial):
    from tools import current_session_service_recovery as scenario
    actual, financial = datetime.fromisoformat(actual), datetime.fromisoformat(financial)
    queries, rolled_back = [], []
    def execute(sql):
        queries.append(sql)
        return SimpleNamespace(fetchone=lambda: (actual,))
    conn = SimpleNamespace(rollback=lambda: rolled_back.append(True), execute=execute)
    issued, expires = scenario._private_issuance_window(conn, financial)
    assert issued == actual and issued <= financial < expires
    assert expires == max(actual, financial) + timedelta(days=1)
    assert queries == ['SELECT clock_timestamp()'] and rolled_back == [True, True]


def _private_signed_lifecycle(case):
    import hashlib
    import json
    from tests.sentinel.test_signed_authority import NOW, claims, signed
    document = claims(not_before='2026-08-14T00:00:00Z' if case == 'future' else '2026-08-13T00:00:00Z')
    raw = signed(document)
    digest = hashlib.sha256(raw).hexdigest()
    sql_now = NOW + timedelta(days=8 if case == 'expired' else 0)
    instant = lambda key: datetime.fromisoformat(document[key].replace('Z', '+00:00'))
    row = (document['issuer_generation'], digest, raw, json.loads(raw), document,
        json.loads(raw)['key_id'], document['certificate_id'], document['issuer_generation'],
        document['supersedes_certificate_sha256'], instant('not_before'), instant('expires_at'),
        'ACTIVE', False, False, sql_now)
    return raw, digest, sql_now, row


@pytest.mark.parametrize('case', ['valid', 'future', 'expired'])
def test_real_sql_idle_lifecycle_guard_keeps_future_and_expired_authority_refusals(case):
    from sentinel import authority, automation_runtime
    from tests.sentinel.test_signed_authority import ROOTS
    raw, digest, sql_now, row = _private_signed_lifecycle(case)
    queries = []
    class Cursor:
        def __enter__(self): return self
        def __exit__(self, *_args): pass
        def execute(self, sql): queries.append(sql)
        def fetchone(self): return row
    runtime = object.__new__(automation_runtime.ProductionAutomation)
    runtime._idle_foreground_deadline = None
    conn = SimpleNamespace(cursor=Cursor)
    if case == 'valid':
        assert runtime._idle_certificate_identity(conn, expected_sha256=digest).certificate_sha256 == digest
        assert authority.verify_signed_certificate(raw, now=sql_now, trust_roots=ROOTS).certificate_sha256 == digest
    else:
        with pytest.raises(authority.AuthorityRefused, match='lifecycle changed'):
            runtime._idle_certificate_identity(conn, expected_sha256=digest)
        with pytest.raises(authority.AuthorityRefused, match='not yet valid' if case == 'future' else 'expired'):
            authority.verify_signed_certificate(raw, now=sql_now, trust_roots=ROOTS)
    assert len(queries) == 1 and 'clock_timestamp()' in queries[0]


@pytest.mark.parametrize('case', ['future', 'expired'])
def test_real_sql_lifecycle_time_guard_removal_is_detected(monkeypatch, case):
    from sentinel import automation_runtime
    method = automation_runtime.ProductionAutomation._idle_certificate_identity
    source = textwrap.dedent(inspect.getsource(method))
    needle = ('row[14] < not_before.astimezone(timezone.utc)' if case == 'future'
              else 'row[14] >= expires_at.astimezone(timezone.utc)')
    assert source.count(needle) == 1
    namespace = dict(vars(automation_runtime))
    exec(source.replace(needle, 'False'), namespace)
    monkeypatch.setattr(automation_runtime.ProductionAutomation, '_idle_certificate_identity',
                        namespace['_idle_certificate_identity'])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_real_sql_idle_lifecycle_guard_keeps_future_and_expired_authority_refusals(case)


@pytest.mark.parametrize('financial_expired', [False, True])
def test_manual_authority_preflight_checks_actual_and_generated_instants(monkeypatch, financial_expired):
    from sentinel import authority, automation_runtime
    from tests.sentinel.test_signed_authority import ROOTS
    from tools import current_session_service_recovery as scenario
    raw, digest, actual, row = _private_signed_lifecycle('valid')
    observed, queries = [], []
    class Cursor:
        def __enter__(self): return self
        def __exit__(self, *_args): pass
        def execute(self, sql): queries.append(sql)
        def fetchone(self): return row
    def execute(sql):
        queries.append(sql)
        return SimpleNamespace(fetchone=lambda: (actual,))
    def load(reader, *, now):
        assert reader is conn
        observed.append(now)
        return authority.verify_signed_certificate(raw, now=now, trust_roots=ROOTS)
    monkeypatch.setattr(authority, 'load_active_signed_certificate', load)
    conn = SimpleNamespace(rollback=lambda: None, cursor=Cursor, execute=execute)
    runtime = object.__new__(automation_runtime.ProductionAutomation)
    runtime._idle_foreground_deadline = None
    financial = actual + timedelta(days=8 if financial_expired else 3)
    if financial_expired:
        with pytest.raises(authority.AuthorityRefused, match='expired'):
            scenario._require_private_authority_clocks(conn, runtime, digest, financial)
    else:
        scenario._require_private_authority_clocks(conn, runtime, digest, financial)
    assert observed == [actual, financial]
    assert len(queries) == 2 and all('clock_timestamp()' in query for query in queries)


@pytest.mark.parametrize('phase,disposition', [
    ('RECOVER', 'READY_TO_EXECUTE'), ('RECOVER', 'RECONCILE'), ('RECOVER', 'SUCCEEDED'),
    ('EXECUTE', 'READY_TO_EXECUTE'), ('PREFLIGHT_RECOVER', 'READY_TO_EXECUTE'),
])
def test_owned_result_fault_follows_canonical_completion_only_for_exact_recovery(tmp_path, monkeypatch, phase, disposition):
    import threading
    import json
    event = threading.Event()
    receipt = tmp_path/'worker-B.recovery-result.json'
    callbacks, pauses = [], []
    args, options = (object(), object()), dict(phase=phase, permit=object(), heartbeat_conn_factory=object())
    original = dict(disposition=disposition, original_financial_result='retained')
    async def invoke(*received, **kwargs):
        assert not event.is_set(), 'result signal preceded canonical callback'
        assert received == args and kwargs == options
        callbacks.append(True)
        return original
    async def sleep(seconds):
        assert callbacks == [True] and event.is_set(), 'fault preceded completed canonical callback'
        assert json.loads(receipt.read_bytes()) == original, 'real result was not retained before the signal'
        pauses.append(seconds)
    monkeypatch.setattr(worker_fixture.asyncio, 'sleep', sleep)
    if phase == 'RECOVER' and disposition == 'READY_TO_EXECUTE':
        with pytest.raises(AssertionError, match='not killed within ten seconds'):
            asyncio.run(worker_fixture._invoke_before_owned_result_publication(invoke, event, receipt, *args, **options))
        assert event.is_set() and pauses == [10]
    else:
        assert asyncio.run(worker_fixture._invoke_before_owned_result_publication(invoke, event, receipt, *args, **options)) is original
        assert not event.is_set() and pauses == [] and not receipt.exists()
    assert callbacks == [True]


def test_failed_original_callback_never_signals_the_owned_result_fault(tmp_path):
    import threading
    event = threading.Event()
    primary = RuntimeError('canonical recovery failed')
    async def invoke(*args, **kwargs):
        raise primary
    with pytest.raises(RuntimeError) as found:
        asyncio.run(worker_fixture._invoke_before_owned_result_publication(invoke, event,
            tmp_path/'never-created.json', phase='RECOVER'))
    assert found.value is primary and not event.is_set()


@pytest.mark.parametrize('name', ['private-whole-service-A', 'private-whole-service-C', 'private-whole-service-D', 'foreign'])
def test_post_recovery_fault_option_is_owned_by_only_worker_b(tmp_path, monkeypatch, name):
    monkeypatch.setattr(worker_fixture.multiprocessing, 'get_context', lambda *_: SimpleNamespace(
        Event=lambda: pytest.fail('foreign fault reached process creation'),
        Pipe=lambda **_: pytest.fail('foreign fault reached process creation')))
    with pytest.raises(AssertionError, match='fault belongs only to owned worker B'):
        with worker_fixture.whole_service_process(lambda *_: pytest.fail('foreign factory called'),
                name=name, evidence_path=tmp_path/'never-created.json', pause_after_recover_ready=True):
            pytest.fail('foreign worker started')


def test_result_fault_phase_guard_removal_is_detected(tmp_path, monkeypatch):
    source = inspect.getsource(worker_fixture._invoke_before_owned_result_publication)
    needle = "kwargs.get('phase') == 'RECOVER'"
    assert source.count(needle) == 1
    namespace = dict(vars(worker_fixture))
    exec(source.replace(needle, 'True'), namespace)
    monkeypatch.setattr(worker_fixture, '_invoke_before_owned_result_publication',
                        namespace['_invoke_before_owned_result_publication'])
    with pytest.raises(AssertionError, match='not killed within ten seconds'):
        test_owned_result_fault_follows_canonical_completion_only_for_exact_recovery(tmp_path, monkeypatch, 'EXECUTE', 'READY_TO_EXECUTE')


@pytest.mark.parametrize('failure', ['permission', 'disk_full', 'short_write', 'oversize'])
def test_result_receipt_failure_never_signals_readiness_or_pauses(monkeypatch, failure):
    from contextlib import nullcontext
    import errno
    import threading
    ready = threading.Event()
    original = dict(disposition='READY_TO_EXECUTE', diagnostic={'protected_cohort': {'reserved_cash': '123.45'}})
    if failure == 'oversize':
        original['extra'] = 'x' * (2 * 1024**2)
    invoked, opened = [], []
    async def invoke(*args, **kwargs):
        invoked.append(True)
        return original
    async def no_pause(*args):
        pytest.fail('failed receipt publication reached the readiness pause')
    def open_receipt(mode):
        opened.append(mode)
        assert mode == 'xb' and invoked == [True] and not ready.is_set()
        if failure == 'permission':
            raise PermissionError('private receipt unwritable')
        def write(raw):
            if failure == 'disk_full':
                raise OSError(errno.ENOSPC, 'private receipt storage full')
            return len(raw)-1
        return nullcontext(SimpleNamespace(write=write, flush=lambda: pytest.fail('incomplete write was flushed')))
    monkeypatch.setattr(worker_fixture.asyncio, 'sleep', no_pause)
    expected = PermissionError if failure == 'permission' else OSError if failure == 'disk_full' else AssertionError
    with pytest.raises(expected):
        asyncio.run(worker_fixture._invoke_before_owned_result_publication(invoke, ready,
            SimpleNamespace(open=open_receipt), phase='RECOVER'))
    assert invoked == [True] and not ready.is_set()
    assert opened == ([] if failure == 'oversize' else ['xb'])


def test_result_fault_worker_owner_guard_removal_is_detected(tmp_path, monkeypatch):
    source = inspect.getsource(worker_fixture.whole_service_process)
    tree = ast.parse(source)
    function = tree.body[0]
    owners = [node for node in function.body if isinstance(node, ast.Assert)
              and isinstance(node.msg, ast.Constant) and node.msg.value == 'fault belongs only to owned worker B']
    assert len(owners) == 1
    function.body.remove(owners[0])
    namespace = dict(vars(worker_fixture))
    exec(compile(ast.fix_missing_locations(tree), '<removed-fault-owner>', 'exec'), namespace)
    monkeypatch.setattr(worker_fixture, 'whole_service_process', namespace['whole_service_process'])
    with pytest.raises(pytest.fail.Exception, match='foreign fault reached process creation'):
        test_post_recovery_fault_option_is_owned_by_only_worker_b(tmp_path, monkeypatch, 'private-whole-service-D')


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
