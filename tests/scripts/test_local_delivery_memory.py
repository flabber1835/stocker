"""WSL guest availability cannot stand in for Windows physical headroom."""
import inspect
import json
from types import SimpleNamespace
import subprocess

import pytest

from scripts.sentinel_local_delivery import memory, host
from scripts.sentinel_local_delivery.model import DeliveryRefused

GiB = 1024**3


@pytest.fixture(autouse=True)
def isolated_windows_transport(monkeypatch):
    # Counter parsing is independent of the real host's WSL socket namespace.
    monkeypatch.setattr(memory, 'windows_argv', list)


def evidence(available=4*GiB):
    return dict(linux_available_bytes=6*GiB, windows=dict(available_bytes=available,
        total_bytes=16*GiB, paged_pool_bytes=2*GiB, nonpaged_pool_bytes=GiB))


def read(path):
    return 'MemAvailable: 6291456 kB\n' if path.endswith('meminfo') else '6.18.0-microsoft-standard-WSL2'


def test_windows_and_linux_counters_remain_separate_and_bounded():
    calls = []
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(stdout=json.dumps(evidence()['windows']).encode())
    assert memory.observe(read_text=read, run=run) == evidence()
    argv, options = calls[0]
    assert argv[:4] == ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command']
    assert options == dict(capture_output=True, timeout=5, check=True)


@pytest.mark.parametrize('bad', [b'{}', b'null', b'broken', b'x'*8193,
    json.dumps(dict(evidence()['windows'], available_bytes=True)).encode(),
    json.dumps(dict(evidence()['windows'], available_bytes=17*GiB)).encode()])
def test_unmeasured_or_malformed_windows_cannot_fall_back_to_guest(bad):
    with pytest.raises(DeliveryRefused, match='UNMEASURED'):
        memory.observe(read_text=read, run=lambda *a, **kw:SimpleNamespace(stdout=bad))


@pytest.mark.parametrize('error', [FileNotFoundError(), subprocess.TimeoutExpired('powershell', 5),
                                  subprocess.CalledProcessError(1,'powershell')])
def test_windows_counter_failure_refuses_extra_work(error):
    def fail(*args, **kwargs):
        raise error
    with pytest.raises(DeliveryRefused, match='UNMEASURED'):
        memory.observe(read_text=read, run=fail)


def test_missing_windows_transport_refuses_before_a_counter_process(monkeypatch):
    def unavailable(_):
        raise OSError('relay unavailable')
    monkeypatch.setattr(memory, 'windows_argv', unavailable)
    with pytest.raises(DeliveryRefused, match='UNMEASURED'):
        memory.observe(read_text=read, run=lambda *a, **kw:pytest.fail('counter launched'))


def test_non_wsl_has_no_windows_dependency():
    def native(path):
        return read(path) if path.endswith('meminfo') else '6.18.0-linux'
    assert memory.observe(read_text=native, run=pytest.fail) == dict(linux_available_bytes=6*GiB, windows=None)


@pytest.mark.parametrize('available,allowed', [(GiB+384*1024**2,True), (GiB+384*1024**2-1,False),
                                           (540*1024**2,False)])
def test_windows_reserve_is_independent_of_large_guest_availability(available, allowed):
    if allowed:
        memory.require_headroom(384*1024**2, evidence(available))
    else:
        with pytest.raises(DeliveryRefused, match='WINDOWS_MEMORY_PRESSURE'):
            memory.require_headroom(384*1024**2, evidence(available))


@pytest.mark.parametrize('argv,expected', [(['--memory','384m'],384*1024**2),
    (['--memory=1g'],GiB), (['-m','128m'],128*1024**2), (['--memory','1024'],1024)])
def test_actual_docker_bound_is_used(argv, expected):
    assert memory.container_budget(['docker','run',*argv,'image']) == expected


@pytest.mark.parametrize('command', [
    ['python', '-B', '-m', 'sentinel.shadow_drain_observer', '--timeout', '180'],
    ['python', '-m', 'pytest', '--memory', '8g'],
    ['-m', '8g'],
])
def test_container_command_cannot_change_the_docker_memory_bound(command):
    argv = ['docker', 'run', '--rm', '-i', '--network', 'none', '--read-only',
            '--memory', '128m', '--entrypoint', 'python', 'sha256:'+'a'*64, *command]
    assert memory.container_budget(argv) == 128*1024**2


@pytest.mark.parametrize('argv', [
    ['image', 'python', '--memory', '128m'],
    ['--entrypoint', 'python', 'image', '-m', '128m'],
    ['--memory', '128m', '-m', '256m', 'image', 'python'],
    ['--memory', '128m', '--unknown-option', 'value', 'image'],
    ['--memory', '128m', '--'],
])
def test_command_flags_or_ambiguous_docker_options_cannot_admit_work(argv):
    with pytest.raises(DeliveryRefused, match='BOUND_REQUIRED'):
        memory.container_budget(['docker', 'run', *argv])


def test_option_values_and_explicit_separator_have_their_own_boundaries():
    assert memory.container_budget(['docker', 'run', '--memory=128m',
        '--entrypoint', '-m', '--env', 'SETTING=--memory=8g', '--', 'image',
        '--memory', '8g']) == 128*1024**2


def test_image_boundary_guard_has_an_executed_falsifier():
    source = inspect.getsource(memory.container_budget)
    guard = 'break  # IMAGE ends Docker options.'
    assert source.count(guard) == 1
    namespace = dict(vars(memory))
    exec(source.replace(guard, 'i += 1; continue'), namespace)
    args = ['docker', 'run', '--memory', '128m', 'image', 'python', '-m', 'module']
    assert memory.container_budget(args) == 128*1024**2
    with pytest.raises(DeliveryRefused):
        namespace['container_budget'](args)


@pytest.mark.parametrize('argv', [[], ['--memory','0'], ['--memory','-1'], ['--memory','max'],
    ['--memory','384m','--memory','768m'], ['--memory=384m','-m','768m'], ['--memory']])
def test_unbounded_or_ambiguous_new_container_refuses(argv):
    with pytest.raises(DeliveryRefused, match='BOUND_REQUIRED'):
        memory.container_budget(['docker','run',*argv])


def test_real_host_refuses_before_launch_and_retains_both_counters(tmp_path, monkeypatch):
    worker = host.Host.__new__(host.Host)
    worker.operation_dir = tmp_path
    worker.clean = {}
    monkeypatch.setattr(memory, 'observe', lambda:evidence(540*1024**2))
    monkeypatch.setattr(host.subprocess, 'run', lambda *a,**kw:pytest.fail('additional work launched'))
    with pytest.raises(DeliveryRefused, match='WINDOWS_MEMORY_PRESSURE'):
        worker.run(['docker','run','--memory','384m','private-image'])
    records = list(tmp_path.glob('memory-admission-*.json'))
    assert len(records) == 1
    value = json.loads(records[0].read_bytes())
    assert value['windows']['available_bytes'] == 540*1024**2
    assert value['linux_available_bytes'] == 6*GiB
    assert value['budget_bytes'] == 384*1024**2 and value['reserve_bytes'] == GiB


def test_windows_guard_has_an_executed_falsifier(monkeypatch):
    def refuses():
        with pytest.raises(DeliveryRefused, match='WINDOWS_MEMORY_PRESSURE'):
            memory.require_headroom(384*1024**2, evidence(540*1024**2))
    refuses()
    source = inspect.getsource(memory.require_headroom)
    guard = "evidence['windows']['available_bytes'] < required"
    assert source.count(guard) == 1
    namespace = {}
    exec(compile(source.replace(guard,'False'),'<removed host guard>','exec'),vars(memory),namespace)
    monkeypatch.setattr(memory,'require_headroom',namespace['require_headroom'])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        refuses()


def test_linux_pressure_refuses_even_with_sufficient_windows_memory():
    value = evidence()
    value['linux_available_bytes'] = GiB
    with pytest.raises(DeliveryRefused, match='LINUX_MEMORY_PRESSURE'):
        memory.require_headroom(384*1024**2,value)


def test_each_new_worker_reobserves_headroom_instead_of_reusing_pass(tmp_path, monkeypatch):
    worker = host.Host.__new__(host.Host)
    worker.request = {}
    worker.operation_dir = tmp_path
    worker.clean = {}
    samples = iter([evidence(),evidence(540*1024**2)])
    calls = []
    monkeypatch.setattr(memory,'observe',lambda:next(samples))
    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv,0,stdout=b'',stderr=b'')
    monkeypatch.setattr(host.subprocess,'run',run)
    command = ['docker','run','--memory','384m','private-image']
    worker.run(command)
    with pytest.raises(DeliveryRefused,match='WINDOWS_MEMORY_PRESSURE'):
        worker.run(command)
    assert len(calls) == 1
    assert len(list(tmp_path.glob('memory-admission-*.json'))) == 2


def test_compose_admission_uses_exact_selected_ceiling_and_retains_refusal(tmp_path, monkeypatch):
    monkeypatch.setattr(memory,'observe',lambda:evidence(540*1024**2))
    target = tmp_path/'admission.json'
    with pytest.raises(DeliveryRefused,match='WINDOWS_MEMORY_PRESSURE'):
        memory.admit_compose({'selected':{'mem_limit':384*1024**2}},'selected',target)
    value = json.loads(target.read_bytes())
    assert value['service'] == 'selected' and value['budget_bytes'] == 384*1024**2
    assert value['observed']['windows']['available_bytes'] == 540*1024**2


@pytest.mark.parametrize('budget',[None,True,0,-1,'384m'])
def test_unknown_or_unbounded_compose_service_refuses_before_observation(tmp_path, monkeypatch, budget):
    monkeypatch.setattr(memory,'observe',pytest.fail)
    before=set(tmp_path.iterdir())
    with pytest.raises(DeliveryRefused,match='BOUND_REQUIRED'):
        memory.admit_compose({'selected':{'mem_limit':budget}},'selected',tmp_path/'none.json')
    assert set(tmp_path.iterdir()) == before
