"""All-hour owner/scope checks; never execute the manual process scenario."""
import ast
from datetime import datetime, timezone
import inspect
import importlib
import json

import pytest

from tools import current_session_qualification as owner


def test_exact_manual_owner_is_registered_without_becoming_an_installation_gate():
    registered, digest = owner.read_registry()
    assert registered == owner.EXPECTED and len(digest) == 64
    assert registered['authority_effect'] == 'NONE'
    assert registered['installation_gate'] is False
    assert registered['live_money_qualified'] is False
    assert registered['opening_timing_qualified'] is False
    assert registered['expected_scenarios'] == 1


@pytest.mark.parametrize('change', [
    {'owner': 'other'}, {'selector': 'tests/sentinel/test_other.py::test_other'},
    {'authority_effect': 'LIVE'}, {'installation_gate': True},
    {'expected_scenarios': True}, {'native_broker_calls': False}, {'unexpected': 'field'},
])
def test_manual_registry_cannot_change_identity_scope_or_authority(tmp_path, change):
    path = tmp_path / 'owner.json'
    path.write_text(json.dumps(owner.EXPECTED | change))
    with pytest.raises(owner.SessionQualificationRefused, match='EXACT_MANUAL_OWNER'):
        owner.read_registry(path)


def test_manual_registry_rejects_duplicate_fields(tmp_path):
    path = tmp_path / 'owner.json'
    path.write_text('{"owner":"a","owner":"b"}')
    with pytest.raises(owner.SessionQualificationRefused, match='DUPLICATE_OWNER'):
        owner.read_registry(path)


def test_real_calendar_eligibility_does_not_require_skipping_an_all_hour_test():
    before = owner.session_status(datetime(2026, 10, 24, 16, tzinfo=timezone.utc))
    after = owner.session_status(datetime(2026, 10, 26, 14, tzinfo=timezone.utc))
    assert before['result'] == 'ELIGIBLE_PREOPEN_SESSION'
    assert before['original_execute_at'] == '2026-10-26T13:31:00+00:00'
    assert after['result'] == 'BLOCKED_CURRENT_SESSION'
    with pytest.raises(owner.SessionQualificationRefused, match='AWARE_ACTUAL'):
        owner.session_status(datetime(2026, 10, 24))


def junit(tmp_path, *, case=owner.CASE, classname='tools.current_session_service_recovery', status=''):
    path = tmp_path / 'scenario.xml'
    path.write_text(f'<testsuite><testcase name="{case}" classname="{classname}">{status}</testcase></testsuite>')
    return path


def test_manual_junit_requires_the_single_exact_scenario(tmp_path):
    assert len(owner.require_junit(junit(tmp_path))) == 64


@pytest.mark.parametrize('change', [
    {'case': 'test_wrong'}, {'classname': 'tests.sentinel.test_current_service_recovery'},
    {'status': '<skipped/>'}, {'status': '<failure/>'}, {'status': '<error/>'},
])
def test_manual_junit_cannot_turn_other_or_nonpassing_evidence_into_a_pass(tmp_path, change):
    with pytest.raises(owner.SessionQualificationRefused, match='EXACT_PASSING_MANUAL'):
        owner.require_junit(junit(tmp_path, **change))


def test_manual_junit_cannot_hide_a_second_case(tmp_path):
    path = junit(tmp_path)
    path.write_text(path.read_text().replace('</testsuite>', '<testcase name="extra"/></testsuite>'))
    with pytest.raises(owner.SessionQualificationRefused, match='EXACT_PASSING_MANUAL'):
        owner.require_junit(path)


def test_blocked_actual_session_refuses_before_evidence_or_private_host(tmp_path, monkeypatch):
    monkeypatch.setattr(owner, 'read_registry', lambda: (owner.EXPECTED, 'a' * 64))
    monkeypatch.setattr(owner, 'session_status', lambda _now: {'result': 'BLOCKED_CURRENT_SESSION'})
    monkeypatch.setattr(owner, 'require_private_host', lambda _env: pytest.fail('private host must remain untouched'))
    output = tmp_path / 'must-not-exist'
    with pytest.raises(owner.SessionQualificationRefused, match='CURRENT_PREOPEN_SESSION_UNAVAILABLE'):
        owner.run(output)
    assert not output.exists()


def test_private_context_and_provider_credentials_are_not_optional():
    with pytest.raises(owner.SessionQualificationRefused, match='OWNED_PRIVATE_POSTGRES'):
        owner.require_private_host({})
    with pytest.raises(owner.SessionQualificationRefused, match='PROVIDER_CREDENTIAL'):
        owner.require_private_host({'ALPACA_API_KEY': 'must-not-be-used'})


def test_manual_runner_refuses_production_physical_identity_before_connecting():
    with pytest.raises(owner.SessionQualificationRefused, match='PRODUCTION_DATABASE_FORBIDDEN'):
        owner.require_private_host({'SENTINEL_PRIVATE_PG16_URL': 'not-used',
            'SENTINEL_PRIVATE_PG16_SYSTEM_ID': '7691913275518591014',
            'SENTINEL_PRIVATE_QUALIFICATION_TOKEN': 'not-used'})


def _shared_source_mutation_is_bound(tmp_path, inventory):
    (tmp_path/'sentinel').mkdir()
    (tmp_path/'shared').mkdir()
    (tmp_path/'sentinel/entry.py').write_text('entry = 1\n')
    shared = tmp_path/'shared/transition.py'
    shared.write_text('transition = 1\n')
    before = inventory(tmp_path)
    shared.write_text('transition = 2\n')
    assert inventory(tmp_path) != before, 'shared source mutation was not bound'


def test_remote_source_inventory_includes_shared_transition_bytes(tmp_path):
    from tools import current_session_ci as remote
    _shared_source_mutation_is_bound(tmp_path, remote.source_inventory)
    assert set(remote.source_inventory(tmp_path)) == {'sentinel/entry.py', 'shared/transition.py'}


def test_removing_shared_source_binding_is_detected(tmp_path):
    from tools import current_session_ci as remote
    source = inspect.getsource(remote.source_inventory)
    guard = "('sentinel', 'shared')"
    assert source.count(guard) == 1
    namespace = dict(vars(remote))
    exec(source.replace(guard, "('sentinel',)"), namespace)
    with pytest.raises(AssertionError, match='shared source mutation'):
        _shared_source_mutation_is_bound(tmp_path, namespace['source_inventory'])


def test_manual_scenario_retains_real_guard_and_has_no_skip_or_all_hour_collection():
    scenario = owner.ROOT / owner.MODULE
    source = scenario.read_text()
    tree = ast.parse(source)
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name.startswith('test_')]
    assert [node.name for node in functions] == [owner.CASE]
    assert 'CURRENT_PREOPEN_SESSION_UNAVAILABLE' in source
    assert 'pytest.skip(' not in source and 'pytest.mark.skip' not in source
    ordinary = (owner.ROOT / 'tests/sentinel/test_current_service_recovery.py').read_text()
    assert owner.CASE not in ordinary
    assert 'pytest.skip(' not in ordinary and 'pytest.mark.skip' not in ordinary
    assert not owner.MODULE.startswith('tests/')


def test_manual_module_and_explicit_fixtures_import_without_running_the_scenario():
    module = importlib.import_module('tools.current_session_service_recovery')
    assert callable(getattr(module, owner.CASE))
    assert callable(module.current) and callable(module.conn) and callable(module.cluster)
    assert callable(module.isolated_source_cache)


def test_original_actual_session_guard_falsifier_still_prevents_the_first_mutation(tmp_path, monkeypatch):
    class ReachedMutation(Exception):
        pass
    monkeypatch.setattr(owner, 'read_registry', lambda: (owner.EXPECTED, 'a' * 64))
    monkeypatch.setattr(owner, 'session_status', lambda _now: {'result': 'BLOCKED_CURRENT_SESSION'})
    def first_mutation(_self, *_args, **_kwargs):
        raise ReachedMutation
    monkeypatch.setattr(type(tmp_path), 'mkdir', first_mutation)
    with pytest.raises(owner.SessionQualificationRefused, match='CURRENT_PREOPEN_SESSION_UNAVAILABLE'):
        owner.run(tmp_path / 'new')
    source = inspect.getsource(owner.run)
    needle = "require(status['result'] == 'ELIGIBLE_PREOPEN_SESSION', 'CURRENT_PREOPEN_SESSION_UNAVAILABLE')"
    assert needle in source
    broken = source.replace(needle, 'require(True, "removed guard")', 1)
    namespace = {}
    exec(compile(broken, '<manual-session-guard-mutant>', 'exec'), vars(owner), namespace)
    # Keep the real branch boundary out of this small pure mutation check.
    monkeypatch.setattr(owner.sys, 'platform', 'linux')
    with pytest.raises(ReachedMutation):
        namespace['run'](tmp_path / 'new')


@pytest.mark.parametrize('event,campaign', [('pull_request', 'current-session'),
    ('push', 'current-session'), ('workflow_dispatch', 'all')])
def test_remote_owner_requires_the_explicit_manual_dispatch(event, campaign):
    from tools import current_session_ci as remote
    with pytest.raises(owner.SessionQualificationRefused, match='EXPLICIT_MANUAL_DISPATCH'):
        remote.current_claim('a'*40, {'GITHUB_EVENT_NAME': event,
            'SENTINEL_CURRENT_SESSION_CAMPAIGN': campaign})


def test_remote_blocked_session_cannot_start_container_or_pytest(tmp_path, monkeypatch):
    from tools import current_session_ci as remote
    monkeypatch.setenv('GITHUB_EVENT_NAME', 'workflow_dispatch')
    monkeypatch.setenv('SENTINEL_CURRENT_SESSION_CAMPAIGN', 'current-session')
    monkeypatch.setattr(owner, 'session_status', lambda _: {'result': 'BLOCKED_CURRENT_SESSION'})
    monkeypatch.setattr(remote, 'docker', lambda *_, **__: pytest.fail('BLOCKED must not launch Docker'))
    monkeypatch.setattr(remote.subprocess, 'run', lambda *_, **__: pytest.fail('BLOCKED must not launch pytest'))
    assert remote.host(tmp_path, 'a'*40, 'unused')['result'] == 'BLOCKED_CURRENT_SESSION'
    assert remote.inside(tmp_path, 'a'*40)['result'] == 'BLOCKED_CURRENT_SESSION'
    assert not (tmp_path/'scenario.xml').exists()


def _remote_host_fixture(tmp_path, monkeypatch, fault=None):
    from subprocess import CompletedProcess, TimeoutExpired
    from tools import current_session_ci as remote
    from scripts.sentinel_local_delivery import memory
    source = 'a'*40
    claim = {**owner.EXPECTED, 'result': 'ELIGIBLE_PREOPEN_SESSION', 'source_git_sha': source,
        'registry_sha256': '1'*64, 'scenario_sha256': '2'*64, 'source_inventory_sha256': '3'*64}
    monkeypatch.setattr(remote, 'current_claim', lambda *_args, **_kwargs: claim)
    monkeypatch.setattr(remote.subprocess, 'check_output', lambda *_args, **_kwargs: source+'\n')
    calls, state = [], {}
    native, image = 'c'*64, 'sha256:'+'d'*64
    log = tmp_path/'scenario.log'
    log.write_text('one exact manual scenario passed\n')
    xml = junit(tmp_path, case='wrong' if fault == 'wrong_junit' else owner.CASE,
                status='<skipped/>' if fault == 'skipped_junit' else '')
    scenario = {**claim, 'result': 'PASS', 'memory_events': {'oom': 0, 'oom_kill': 0},
        'log_sha256': owner.file_sha(log, 8*1024**2), 'junit_sha256': owner.file_sha(xml, 2*1024**2)}
    if fault == 'late_oom':
        scenario['memory_events']['oom_kill'] = 1
    owner.write_new(tmp_path/'scenario-result.json', scenario)
    def execute(*args, **kwargs):
        calls.append(args)
        if args[:2] == ('image', 'inspect'):
            revision = 'b'*40 if fault == 'wrong_image' else source
            value = [{'Id': image, 'Config': {'Labels': {'org.opencontainers.image.revision': revision}}}]
        elif args[0] == 'create':
            state['operation'] = args[args.index('--label')+1].split('=', 1)[1]
            if fault == 'create_timeout':
                raise TimeoutExpired('docker create', 60)
            return CompletedProcess(args, 0, stdout=native, stderr='')
        elif args[0] == 'inspect':
            if fault == 'unobservable':
                return CompletedProcess(args, 1, stdout='', stderr='daemon unavailable')
            operation = 'foreign' if fault == 'foreign_owner' else state['operation']
            value = [{'Id': native, 'Image': image, 'Config': {'Labels': {remote.LABEL: operation}},
                'State': {'ExitCode': 9 if fault in {'primary_failure', 'combined_failure'} else 0,
                          'OOMKilled': fault == 'container_oom'}}]
        elif args[0] == 'start':
            assert state.get('admitted') is True
            if fault == 'start_timeout':
                raise TimeoutExpired('docker start', 3500)
            return CompletedProcess(args, 9 if fault in {'primary_failure', 'combined_failure'} else 0,
                                    stdout='', stderr='')
        elif args[0] == 'rm':
            assert args == ('rm', '-f', native)
            if fault == 'combined_failure':
                raise RuntimeError('owned cleanup failed')
            return CompletedProcess(args, 0, stdout=native, stderr='')
        else:
            raise AssertionError(args)
        return CompletedProcess(args, 0, stdout=json.dumps(value), stderr='')
    monkeypatch.setattr(remote, 'docker', execute)
    def admit(limits, service, output):
        assert limits == {owner.OWNER: {'mem_limit': 2*1024**3}} and service == owner.OWNER
        assert any(call[0] == 'create' for call in calls)
        assert not any(call[0] == 'start' for call in calls)
        state['admitted'] = True
    monkeypatch.setattr(memory, 'admit_compose', admit)
    if fault == 'report_write':
        original = owner.write_new
        def write(path, value):
            if path.name == 'container-before-cleanup.json':
                raise OSError('evidence storage unavailable')
            return original(path, value)
        monkeypatch.setattr(owner, 'write_new', write)
    return remote, calls


def test_remote_exact_pass_retains_state_and_cleans_only_the_native_owner(tmp_path, monkeypatch):
    remote, calls = _remote_host_fixture(tmp_path, monkeypatch)
    result = remote.host(tmp_path, 'a'*40, 'qualified-image')
    assert result['result'] == 'PASS' and result['cleanup'] == 'REMOVED_EXACT_OWNER'
    assert (tmp_path/'container-state.json').is_file()
    assert (tmp_path/'container-before-cleanup.json').is_file()
    creation = next(call for call in calls if call[0] == 'create')
    assert '--rm' not in creation and creation[creation.index('--network')+1] == 'none'
    assert creation[creation.index('--memory')+1] == creation[creation.index('--memory-swap')+1] == '2g'
    assert creation[creation.index('--cpus')+1] == '1'
    assert creation[creation.index('--pids-limit')+1] == '512'


@pytest.mark.parametrize('fault', ['report_write', 'primary_failure', 'start_timeout',
    'create_timeout', 'combined_failure', 'wrong_junit', 'skipped_junit', 'late_oom', 'container_oom'])
def test_remote_failures_never_pass_and_still_attempt_exact_cleanup(tmp_path, monkeypatch, fault):
    remote, calls = _remote_host_fixture(tmp_path, monkeypatch, fault)
    result = remote.host(tmp_path, 'a'*40, 'qualified-image')
    assert result['result'] == 'REFUSED'
    assert any(call[0] == 'rm' for call in calls)
    if fault == 'combined_failure':
        assert result['failure_code'] == 'MANUAL_CONTAINER_DID_NOT_PASS'
        assert result['cleanup_failure'] == 'RuntimeError'


@pytest.mark.parametrize('fault', ['foreign_owner', 'unobservable'])
def test_remote_cleanup_never_deletes_an_unproved_owner(tmp_path, monkeypatch, fault):
    remote, calls = _remote_host_fixture(tmp_path, monkeypatch, fault)
    result = remote.host(tmp_path, 'a'*40, 'qualified-image')
    assert result['result'] == 'REFUSED'
    assert not any(call[0] == 'rm' for call in calls)


def test_remote_wrong_source_image_refuses_before_container_creation(tmp_path, monkeypatch):
    remote, calls = _remote_host_fixture(tmp_path, monkeypatch, 'wrong_image')
    with pytest.raises(owner.SessionQualificationRefused, match='EXACT_SOURCE_IMAGE'):
        remote.host(tmp_path, 'a'*40, 'qualified-image')
    assert not any(call[0] == 'create' for call in calls)


def test_remote_wrong_checkout_refuses_before_any_docker_call(tmp_path, monkeypatch):
    remote, calls = _remote_host_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(remote.subprocess, 'check_output', lambda *_args, **_kwargs: 'b'*40+'\n')
    with pytest.raises(owner.SessionQualificationRefused, match='EXACT_SOURCE_CHECKOUT'):
        remote.host(tmp_path, 'a'*40, 'qualified-image')
    assert calls == []


def test_remote_dispatch_guard_has_a_behavioral_falsifier(monkeypatch):
    from tools import current_session_ci as remote
    source = inspect.getsource(remote.current_claim)
    needle = "env.get('GITHUB_EVENT_NAME') == 'workflow_dispatch'"
    assert source.count(needle) == 1
    namespace = dict(vars(remote))
    exec(source.replace(needle, 'True'), namespace)
    monkeypatch.setattr(remote, 'current_claim', namespace['current_claim'])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_remote_owner_requires_the_explicit_manual_dispatch('pull_request', 'current-session')


def _require_remote_workflow(workflow):
    jobs = workflow['jobs']
    assert set(jobs) == {'qualification-source', 'database-preflight', 'composition', 'acceptance'}
    assert 'if' not in jobs['composition'] and 'if' not in jobs['database-preflight']
    matrix = jobs['composition']['strategy']['matrix']['campaign']
    assert matrix.startswith("${{ fromJSON(github.event_name != 'workflow_dispatch' && '[\"smoke\"]' || ")
    assert "inputs.campaign == 'current-session' && '[\"current-session\"]'" in matrix
    dispatch = workflow.get('on', workflow.get(True))['workflow_dispatch']['inputs']['campaign']
    assert dispatch['default'] == 'all' and dispatch['options'] == ['all', 'positive', 'current-session']
    guard = ("${{ needs.qualification-source.outputs.mode == 'full' && "
             "github.event_name == 'workflow_dispatch' && matrix.campaign == 'current-session' }}")
    manual = [step for step in jobs['composition']['steps']
              if 'tools/current_session_ci.py' in step.get('run', '')]
    assert len(manual) == 2 and all(step.get('if') == guard for step in manual)
    for step in manual:
        assert step.get('env', {}).get('SENTINEL_CURRENT_SESSION_CAMPAIGN') == 'current-session'
        assert '--source-sha "$GITHUB_SHA"' in step['run']
    assert '-manual-current-session' in workflow['concurrency']['group']
    assert jobs['acceptance']['if'] == 'always()'
    assert jobs['acceptance']['steps'][0]['run'] == 'test "$CAMPAIGN_RESULT" = success'
    proof = next(step for step in jobs['composition']['steps']
                 if step.get('name') == 'Record the actual harness checkout identity')
    assert "matrix.campaign == 'smoke'" in proof['if']


def test_remote_workflow_is_manual_and_cannot_replace_ordinary_composition_checks():
    import yaml
    path = owner.ROOT/'.github/workflows/production-composition-harness.yml'
    workflow = yaml.safe_load(path.read_text())
    _require_remote_workflow(workflow)
    manual = next(step for step in workflow['jobs']['composition']['steps']
                  if 'tools/current_session_ci.py host' in step.get('run', ''))
    for predicate in ("github.event_name == 'workflow_dispatch' && ",
                      "needs.qualification-source.outputs.mode == 'full' && "):
        original = manual['if']
        manual['if'] = original.replace(predicate, '', 1)
        assert manual['if'] != original
        with pytest.raises(AssertionError):
            _require_remote_workflow(workflow)
        manual['if'] = original
