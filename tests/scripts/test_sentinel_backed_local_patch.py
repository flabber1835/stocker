"""Backed application roll preserves the legacy path and requires real proof."""
from copy import deepcopy
import hashlib
import importlib
import inspect
import json
import os
from pathlib import Path
import sys
import textwrap

import pytest

ROOT=Path(os.environ.get('SENTINEL_REPO_ROOT') or Path(__file__).resolve().parents[2])
sys.path.insert(0,str(ROOT/'scripts'))
patch=importlib.import_module('sentinel_backed_local_patch')
from tests.scripts import test_sentinel_local_delivery_evidence as fixture



def _released_automation_compose():
    # These compatibility edges belong to the delivered 61d source, not evolving HEAD.
    path = Path(__file__).resolve().parents[1] / 'support/backed-compose-61d7b177.yml.txt'
    raw = path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == 'a2c77bb085f05e4320c97715b9acffd7e8147ff0b51330745d427342bc4970f8'
    return raw


def _without_automation_threads(candidate):
    worker, = patch._AUTOMATION_SERVICE.finditer(candidate)
    assert worker.group().count(patch._AUTOMATION_THREADS_ENV) == 1
    return (candidate[:worker.start()] + worker.group().replace(
        patch._AUTOMATION_THREADS_ENV, b'', 1) + candidate[worker.end():])


@pytest.mark.parametrize('prior_verifier', [False, True])
def test_combined_numeric_role_edge_is_exact(tmp_path, prior_verifier):
    name = 'docker-compose.sentinel-automation.yml'
    candidate = _released_automation_compose()
    previous = _without_automation_threads(candidate)
    if not prior_verifier:
        previous = previous.replace(patch._VERIFIER_THREADS_ENV, b'', 1)
    host, _, _, _ = _backed_compose_host(tmp_path, name, previous, candidate)
    host.verify_compose('predecessor')
    host.install_compose()
    host.verify_compose('candidate')
    for broken in (candidate+b'\n# foreign\n', candidate.replace(b'cpus: 2.0', b'cpus: 3.0'),
                   candidate.replace(b'OPENBLAS_NUM_THREADS: "1"', b'OPENBLAS_NUM_THREADS: "16"', 1)):
        assert not patch._allowed_compose_change(name, previous, broken)


def test_backed_cli_dispatches_terminal_abandonment_with_existing_witness(tmp_path,monkeypatch):
    from types import SimpleNamespace
    witness=tmp_path/'predecessor.json';witness.write_text('{}')
    old={'commit':'1'*40,'image':'sha256:'+'a'*64}
    (tmp_path/'build.json').write_text(json.dumps(dict(foundation=old,
        predecessor_receipt={'path':str(witness),'sha256':patch.sha256_file(witness)})))
    monkeypatch.setattr(patch,'Journal',lambda folder:SimpleNamespace(request={'predecessor':old}))
    events=[]
    monkeypatch.setattr(patch,'BackedHost',lambda *a:events.append('host'))
    class Delivery:
        def __init__(self,*a):pass
        def abandon_drain(self):events.append('abandon')
        def advance(self):pytest.fail('abandonment advanced installation')
    monkeypatch.setattr(patch,'Delivery',Delivery)
    monkeypatch.setattr(patch.cli,'status',lambda folder:{'abandoned':True})
    assert patch.main(['abandon-drain','--operation-dir',str(tmp_path)])==0
    assert events==['host','abandon']


def _backed_compose_host(tmp_path, name, original, candidate):
    originals = {file: (ROOT / file).read_text(encoding='utf-8').encode() for file in patch.COMPOSE}
    originals[name] = original
    host = object.__new__(patch.BackedHost)
    host.source = tmp_path / 'source'
    host.deployment = tmp_path / 'installed'
    host.source.mkdir()
    host.deployment.mkdir()
    for file, original in originals.items():
        (host.source / file).write_bytes(candidate if file == name else original)
        (host.deployment / file).write_bytes(original)
    revision = '1' * 40
    host.git_bytes = lambda _operation, reference: originals[reference.removeprefix(revision + ':')]
    host.request = {'predecessor': {'commit': revision}, 'allowed_delta': [name],
        'qualification': {'source_files': {name: patch.sha256_file(host.source / name)}}}
    return host, name, originals[name], candidate


@pytest.fixture
def verifier_grace_host(tmp_path):
    name = 'docker-compose.sentinel-automation.yml'
    installed = (ROOT / name).read_text(encoding='utf-8').encode()
    installed = installed.replace(b'      interval: 90s\n', b'      interval: 30s\n')
    current_probe = patch._VERIFIER_PROBE.replace(
        b'      interval: 10s\n', b'      interval: 30s\n      start_interval: 5s\n')
    current_probe += b'      start_period: 120s\n'
    candidate_probe = patch._VERIFIER_PROBE + b'      start_period: 120s\n'
    assert installed.count(current_probe) == 1
    candidate = installed.replace(current_probe, candidate_probe, 1)
    previous_probe = patch._VERIFIER_PROBE + b'      start_period: 20s\n'
    original = candidate.replace(candidate_probe, previous_probe, 1)
    return _backed_compose_host(tmp_path, name, original, candidate)


def test_backed_installer_accepts_and_resumes_the_exact_verifier_grace_change(verifier_grace_host):
    host, name, _, candidate = verifier_grace_host
    host.verify_compose('predecessor')
    host.install_compose()
    host.install_compose()
    host.verify_compose('candidate')
    assert (host.deployment / name).read_bytes() == candidate


@pytest.mark.parametrize('fault', ['other_change', 'unqualified', 'unapproved'])
def test_backed_installer_refuses_unqualified_verifier_grace_changes(verifier_grace_host, fault):
    host, name, original, candidate = verifier_grace_host
    if fault == 'other_change':
        (host.source / name).write_bytes(candidate + b'\n# unrelated change\n')
        host.request['qualification']['source_files'][name] = patch.sha256_file(host.source / name)
    elif fault == 'unqualified':
        host.request['qualification']['source_files'][name] = '0' * 64
    else:
        host.request['allowed_delta'] = []
    for action in (lambda: host.verify_compose('predecessor'), host.install_compose):
        with pytest.raises(patch.DeliveryRefused, match='BACKED_COMPOSITION_CHANGE_REFUSED'):
            action()
    assert (host.deployment / name).read_bytes() == original


def test_exact_compose_guard_has_executed_falsifier(verifier_grace_host, monkeypatch):
    monkeypatch.setattr(patch, '_allowed_compose_change', lambda *_: True)
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_backed_installer_refuses_unqualified_verifier_grace_changes(verifier_grace_host, 'other_change')


def _live_observer_compose_pair():
    name = 'docker-compose.sentinel-automation.yml'
    candidate = _without_automation_threads(_released_automation_compose())
    assert candidate.count(patch._VERIFIER_THREADS_ENV) == 1
    candidate = candidate.replace(patch._VERIFIER_THREADS_ENV, b'', 1)
    # Keep the historical fixture independent of the digest-mutation falsifier.
    assert hashlib.sha256(candidate).hexdigest() == '2a432cce312c0e59cff9953da77a0b727a546bf0e47ddef9b4a91629fe952058'
    panel = candidate.index(b'  sentinel-panel:\n')
    next_service = candidate.index(b'  sentinel-authority-permissions:\n')
    original = candidate[:panel] + candidate[next_service:]
    public_files = (b'      SENTINEL_LIVE_CERTIFICATE_PATH: ${SENTINEL_LIVE_CERTIFICATE_PATH:-}\n'
                    b'      SENTINEL_LIVE_TRUST_ROOTS_PATH: ${SENTINEL_LIVE_TRUST_ROOTS_PATH:-}\n')
    mount = (b'      # Read-only signed LIVE lifecycle inputs.\n'
             b'      - type: bind\n'
             b'        source: ${SENTINEL_AUTHORITY_ARTIFACTS_DIR:-./artifacts/authority}\n'
             b'        target: /var/lib/sentinel-authority\n'
             b'        read_only: true\n')
    assert original.count(public_files) == original.count(mount) == 2
    original = original.replace(public_files, b'')
    original = original.replace(b'    volumes:\n' + mount, b'', 1)
    original = original.replace(mount, b'', 1)
    return name, original, candidate


@pytest.mark.parametrize('fault', [None, 'neighbor', 'wrong_predecessor'])
def test_backed_installer_accepts_only_exact_live_observer_wiring(tmp_path, fault):
    name, original, candidate = _live_observer_compose_pair()
    if fault == 'neighbor':
        candidate = candidate.replace(b'mem_limit: 512m', b'mem_limit: 768m', 1)
    if fault == 'wrong_predecessor':
        original = original.replace(b'mem_limit: 512m', b'mem_limit: 768m', 1)
    host, name, original, candidate = _backed_compose_host(tmp_path, name, original, candidate)
    if fault is not None:
        with pytest.raises(patch.DeliveryRefused, match='BACKED_COMPOSITION_CHANGE_REFUSED'):
            host.install_compose()
        assert (host.deployment / name).read_bytes() == original
    else:
        host.verify_compose('predecessor')
        host.install_compose()
        host.verify_compose('candidate')


def test_live_observer_compose_digest_falsifier(tmp_path, monkeypatch):
    name, _, candidate = _live_observer_compose_pair()
    altered = candidate.replace(b'mem_limit: 512m', b'mem_limit: 768m', 1)
    monkeypatch.setattr(patch, '_LIVE_OBSERVER_COMPOSE_SHA256', hashlib.sha256(altered).hexdigest())
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_backed_installer_accepts_only_exact_live_observer_wiring(tmp_path, 'neighbor')


def _verifier_threads_pair():
    name = 'docker-compose.sentinel-automation.yml'
    candidate = _without_automation_threads(_released_automation_compose())
    assert candidate.count(patch._VERIFIER_THREADS_ENV) == 1
    original = candidate.replace(patch._VERIFIER_THREADS_ENV, b'', 1)
    assert hashlib.sha256(original).hexdigest() == '2a432cce312c0e59cff9953da77a0b727a546bf0e47ddef9b4a91629fe952058'
    assert hashlib.sha256(candidate).hexdigest() == patch._VERIFIER_THREADS_CANDIDATE_SHA256
    return name, original, candidate


def test_backed_installer_accepts_and_resumes_exact_verifier_numeric_limits(tmp_path):
    host, name, original, candidate = _backed_compose_host(tmp_path, *_verifier_threads_pair())
    host.verify_compose('predecessor')
    host.install_compose()
    host.install_compose()
    host.verify_compose('candidate')
    assert (host.deployment/name).read_bytes() == candidate
    assert not patch._allowed_compose_change('docker-compose.sentinel.yml', original, candidate)


@pytest.mark.parametrize('fault', ['other_change', 'thread_value', 'other_service', 'memory',
                                 'credentials', 'wrong_predecessor', 'unqualified', 'unapproved'])
def test_backed_installer_refuses_other_numeric_limit_changes(tmp_path, fault):
    name, original, candidate = _verifier_threads_pair()
    if fault == 'other_change':
        candidate += b'\n# unrelated edit\n'
    elif fault == 'thread_value':
        candidate = candidate.replace(b'OPENBLAS_NUM_THREADS: "1"', b'OPENBLAS_NUM_THREADS: "16"', 1)
    elif fault == 'other_service':
        candidate = candidate.replace(b'  sentinel-verifier:\n', b'  other-verifier:\n', 1)
    elif fault == 'memory':
        candidate = candidate.replace(b'    mem_limit: 1g\n', b'    mem_limit: 2g\n', 1)
    elif fault == 'credentials':
        candidate = candidate.replace(patch._VERIFIER_THREADS_ENV,
            patch._VERIFIER_THREADS_ENV + b'      ALPACA_API_KEY: injected\n', 1)
    elif fault == 'wrong_predecessor':
        original += b'\n# foreign predecessor\n'
    host, name, original, _ = _backed_compose_host(tmp_path, name, original, candidate)
    if fault == 'unqualified':
        host.request['qualification']['source_files'][name] = '0'*64
    elif fault == 'unapproved':
        host.request['allowed_delta'] = []
    for action in (lambda: host.verify_compose('predecessor'), host.install_compose):
        with pytest.raises(patch.DeliveryRefused, match='BACKED_COMPOSITION_CHANGE_REFUSED'):
            action()
    assert (host.deployment/name).read_bytes() == original


def test_verifier_numeric_installation_guard_has_executed_falsifier(tmp_path, monkeypatch):
    monkeypatch.setattr(patch, '_allowed_compose_change', lambda *_: True)
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_backed_installer_refuses_other_numeric_limit_changes(tmp_path, 'other_change')


def _verifier_config_pair():
    name, candidate, _ = _live_observer_compose_pair()
    assert hashlib.sha256(candidate).hexdigest() == patch._VERIFIER_CONFIG_CANDIDATE_SHA256
    assert candidate.count(patch._VERIFIER_CONFIG_FORWARDING) == 1
    original = candidate.replace(patch._VERIFIER_CONFIG_FORWARDING, b'', 1)
    assert hashlib.sha256(original).hexdigest() == patch._VERIFIER_CONFIG_PREDECESSOR_SHA256
    return name, original, candidate


def test_backed_installer_accepts_exact_verifier_config_forwarding(tmp_path):
    host, name, original, candidate = _backed_compose_host(
        tmp_path, *_verifier_config_pair())
    assert patch._allowed_compose_change(name, original, candidate)
    assert not patch._allowed_compose_change('docker-compose.sentinel.yml',
                                             original, candidate)
    host.verify_compose('predecessor')
    host.install_compose()
    host.install_compose()
    host.verify_compose('candidate')
    assert (host.deployment / name).read_bytes() == candidate


@pytest.mark.parametrize('fault', [
    'other_change', 'changed_config', 'broker_key', 'wrong_predecessor',
    'unqualified', 'unapproved',
])
def test_backed_installer_refuses_other_verifier_config_changes(tmp_path, fault):
    name, original, candidate = _verifier_config_pair()
    if fault == 'other_change':
        candidate += b'\n# unrelated Compose edit\n'
    elif fault == 'changed_config':
        candidate = candidate.replace(
            b'SENTINEL_AUTOMATION_PUBLICATION_DELAY_SECONDS:-900',
            b'SENTINEL_AUTOMATION_PUBLICATION_DELAY_SECONDS:-901', 1)
    elif fault == 'broker_key':
        candidate = candidate.replace(
            patch._VERIFIER_CONFIG_FORWARDING,
            patch._VERIFIER_CONFIG_FORWARDING + b'      ALPACA_API_KEY: injected\n', 1)
    elif fault == 'wrong_predecessor':
        original += b'\n# unrelated predecessor edit\n'
    host, name, original, _ = _backed_compose_host(
        tmp_path, name, original, candidate)
    if fault == 'unqualified':
        host.request['qualification']['source_files'][name] = '0' * 64
    elif fault == 'unapproved':
        host.request['allowed_delta'] = []
    for action in (lambda: host.verify_compose('predecessor'), host.install_compose):
        with pytest.raises(patch.DeliveryRefused,
                           match='BACKED_COMPOSITION_CHANGE_REFUSED'):
            action()
    assert (host.deployment / name).read_bytes() == original


def test_verifier_config_bytes_guard_has_executed_falsifier(tmp_path, monkeypatch):
    monkeypatch.setattr(patch, '_allowed_compose_change', lambda *_: True)
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_backed_installer_refuses_other_verifier_config_changes(
            tmp_path, 'other_change')


def _automation_cpu_pair():
    name = 'docker-compose.sentinel-automation.yml'
    candidate = (ROOT / name).read_text(encoding='utf-8').encode()
    context = (b'    mem_limit: 2g\n'
               b'    cpus: 2.0\n'
               b'    cap_drop: ["ALL"]\n'
               b'    security_opt: ["no-new-privileges:true"]\n'
               b'    entrypoint: ["python", "-m", "sentinel.automation_supervisor"]\n')
    assert candidate.count(context) == 1
    original = candidate.replace(context, context.replace(b'cpus: 2.0', b'cpus: 1.0'), 1)
    return name, original, candidate


def test_backed_installer_accepts_and_resumes_exact_automation_cpu_change(tmp_path):
    host, name, original, candidate = _backed_compose_host(tmp_path, *_automation_cpu_pair())
    host.verify_compose('predecessor')
    assert (host.deployment / name).read_bytes() == original
    host.install_compose()
    host.install_compose()
    host.verify_compose('candidate')
    assert (host.deployment / name).read_bytes() == candidate


@pytest.mark.parametrize('fault', [
    'wrong_service', 'wrong_memory', 'wrong_entrypoint', 'other_change', 'unqualified', 'unapproved',
])
def test_backed_installer_refuses_unqualified_automation_cpu_changes(tmp_path, fault):
    name, original, candidate = _automation_cpu_pair()
    changes = {
        'wrong_service': (b'  sentinel-automation:\n', b'  other-automation:\n'),
        'wrong_memory': (b'    mem_limit: 2g\n', b'    mem_limit: 3g\n'),
        'wrong_entrypoint': (b'"sentinel.automation_supervisor"', b'"sentinel.other_supervisor"'),
    }
    if fault in changes:
        old, new = changes[fault]
        assert old in original and old in candidate
        original = original.replace(old, new)
        candidate = candidate.replace(old, new)
    if fault == 'other_change':
        candidate += b'\n# unrelated change\n'
    host, name, original, _ = _backed_compose_host(tmp_path, name, original, candidate)
    if fault == 'unqualified':
        host.request['qualification']['source_files'][name] = '0' * 64
    if fault == 'unapproved':
        host.request['allowed_delta'] = []
    for action in (lambda: host.verify_compose('predecessor'), host.install_compose):
        with pytest.raises(patch.DeliveryRefused, match='BACKED_COMPOSITION_CHANGE_REFUSED'):
            action()
    assert (host.deployment / name).read_bytes() == original


def test_exact_automation_cpu_guard_has_executed_falsifier(tmp_path, monkeypatch):
    monkeypatch.setattr(patch, '_allowed_compose_change', lambda *_: True)
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_backed_installer_refuses_unqualified_automation_cpu_changes(tmp_path, 'wrong_service')


def immutable_values_host(tmp_path,monkeypatch):
    host=object.__new__(patch.BackedHost)
    host.deployment=tmp_path;host.literal=importlib.import_module('sentinel_env')
    image='sha256:'+'a'*64
    reference='example.invalid/sentinel@sha256:'+'1'*64
    values=dict(ALPACA_BASE_URL='https://paper-api.alpaca.markets',
        SENTINEL_LOCAL_PAPER_MODE='OWNER_AUTHORIZED_FUNCTION_FIRST_V1',
        SENTINEL_LOCAL_PAPER_ACCOUNT_ID='PAqualification',
        SENTINEL_PAPER_BUY_POLICY='PROTECTED_LIMIT_DAY_V1',SENTINEL_PAPER_BUY_CAP_BPS='100',
        SENTINEL_LOCAL_PAPER_BACKUP_POLICY='REQUIRED_V1',SENTINEL_GIT_COMMIT='1'*40,
        SENTINEL_RUNTIME_IMAGE_REF=reference,SENTINEL_RUNTIME_IMAGE_DIGEST=image,
        SENTINEL_TEST_IMAGE_DIGEST=image,SENTINEL_LOCAL_PAPER_IMAGE=reference,
        SENTINEL_SHADOW_OBSERVATION_ID='original')
    def write():
        (tmp_path/'.env').write_text(''.join(k+'='+json.dumps(v)+'\n' for k,v in values.items()))
    write();calls=[]
    def inspect(host,ref):
        calls.append((host,ref))
        return {'Id':values['SENTINEL_RUNTIME_IMAGE_DIGEST'],'RepoDigests':[ref]}
    monkeypatch.setattr(patch.builder,'_inspect',inspect)
    return host,values,write,calls


def test_repeated_exact_image_resolution_is_one_inspect_but_environment_stays_fresh(tmp_path,monkeypatch):
    host,values,write,calls=immutable_values_host(tmp_path,monkeypatch)
    first=host.load_values()
    values['SENTINEL_SHADOW_OBSERVATION_ID']='changed';write()
    second=host.load_values()
    assert first['SENTINEL_SHADOW_OBSERVATION_ID']=='original'
    assert second['SENTINEL_SHADOW_OBSERVATION_ID']=='changed'
    assert first['SENTINEL_RUNTIME_IMAGE_REF']==second['SENTINEL_RUNTIME_IMAGE_REF']=='sha256:'+'a'*64
    assert len(calls)==1


def test_image_cache_cannot_hide_changed_paper_envelope(tmp_path,monkeypatch):
    host,values,write,calls=immutable_values_host(tmp_path,monkeypatch)
    host.load_values();values['ALPACA_BASE_URL']='https://api.alpaca.markets';write()
    with pytest.raises(patch.DeliveryRefused,match='LOCAL_PAPER_ENVELOPE_CHANGED'):host.load_values()
    assert len(calls)==1


@pytest.mark.parametrize('policy', ['MARKET_DAY_V1', 'FRACTIONAL_MARKET_DAY_V1'])
def test_backed_handoff_preserves_current_market_policy(tmp_path, monkeypatch, policy):
    host, values, write, calls = immutable_values_host(tmp_path, monkeypatch)
    values.update(SENTINEL_PAPER_BUY_POLICY=policy, SENTINEL_PAPER_BUY_CAP_BPS='')
    write()
    assert host.load_values()['SENTINEL_PAPER_BUY_POLICY'] == policy
    from sentinel_local_delivery.host import Host
    archive_off = object.__new__(Host)
    archive_off.deployment, archive_off.literal = host.deployment, host.literal
    with pytest.raises(patch.DeliveryRefused, match='LOCAL_PAPER_ENVELOPE_CHANGED'):
        archive_off.load_values()
    for key, bad in (('SENTINEL_PAPER_BUY_CAP_BPS', '100'),
                     ('SENTINEL_PAPER_DEBUG_WINDOW', 'debug-window'),
                     ('SENTINEL_LOCAL_PAPER_BACKUP_POLICY', ''),
                     ('ALPACA_BASE_URL', 'https://api.alpaca.markets')):
        old = values.get(key, '')
        values[key] = bad
        write()
        with pytest.raises(patch.DeliveryRefused, match='LOCAL_PAPER_ENVELOPE_CHANGED'):
            host.load_values()
        values[key] = old
    assert len(calls) == 1


def test_cached_reference_cannot_accept_changed_runtime_digest(tmp_path,monkeypatch):
    host,values,write,calls=immutable_values_host(tmp_path,monkeypatch)
    host.load_values()
    values['SENTINEL_RUNTIME_IMAGE_DIGEST']=values['SENTINEL_TEST_IMAGE_DIGEST']='sha256:'+'b'*64
    write()
    with pytest.raises(patch.DeliveryRefused,match='RUNTIME_FACTS_DIFFER'):host.load_values()
    assert len(calls)==1


def test_distinct_old_new_immutable_references_have_distinct_entries(tmp_path,monkeypatch):
    host,values,write,calls=immutable_values_host(tmp_path,monkeypatch)
    old=host.load_values()['SENTINEL_RUNTIME_IMAGE_REF']
    values['SENTINEL_RUNTIME_IMAGE_REF']='example.invalid/sentinel@sha256:'+'2'*64
    values['SENTINEL_RUNTIME_IMAGE_DIGEST']=values['SENTINEL_TEST_IMAGE_DIGEST']='sha256:'+'b'*64
    write();new=host.load_values()['SENTINEL_RUNTIME_IMAGE_REF']
    assert old!=new and len(calls)==2 and len(host._immutable_runtime_ids)==2
    host.load_values();assert len(calls)==2


@pytest.mark.parametrize('reference',['mutable:latest','sha256:'+'a'*63,'repo@sha256:'+'A'*64])
def test_immutable_shape_is_checked_before_cache_lookup(tmp_path,monkeypatch,reference):
    host,values,write,calls=immutable_values_host(tmp_path,monkeypatch)
    host._immutable_runtime_ids={reference:values['SENTINEL_RUNTIME_IMAGE_DIGEST']}
    values['SENTINEL_RUNTIME_IMAGE_REF']=reference;write()
    with pytest.raises(patch.DeliveryRefused,match='IMMUTABLE_IMAGE_REQUIRED'):host.load_values()
    assert not calls


def test_failed_or_foreign_repodbinding_is_never_cached(tmp_path,monkeypatch):
    host,values,_write,calls=immutable_values_host(tmp_path,monkeypatch)
    monkeypatch.setattr(patch.builder,'_inspect',lambda *a:{
        'Id':values['SENTINEL_RUNTIME_IMAGE_DIGEST'],'RepoDigests':['foreign@sha256:'+'2'*64]})
    with pytest.raises(patch.DeliveryRefused,match='IMMUTABLE_IMAGE_RESOLUTION_CHANGED'):host.load_values()
    assert not getattr(host,'_immutable_runtime_ids',{})


def test_next_host_instance_resolves_the_same_reference_fresh(tmp_path,monkeypatch):
    host,values,_write,calls=immutable_values_host(tmp_path,monkeypatch)
    host.load_values();host.load_values()
    fresh=object.__new__(patch.BackedHost);fresh.deployment=tmp_path;fresh.literal=host.literal
    fresh.load_values()
    assert [h for h,_ in calls]==[host,fresh]
    assert host._immutable_runtime_ids is not fresh._immutable_runtime_ids


def test_bare_image_id_cannot_resolve_to_a_foreign_image(tmp_path,monkeypatch):
    host,values,write,calls=immutable_values_host(tmp_path,monkeypatch)
    values['SENTINEL_RUNTIME_IMAGE_REF']='sha256:'+'b'*64;write()
    with pytest.raises(patch.DeliveryRefused,match='RUNTIME_FACTS_DIFFER'):host.load_values()
    assert not calls


@pytest.mark.parametrize('invariant',['runtime','reference','resolution'])
def test_removed_immutable_fact_guard_has_an_executed_falsifier(tmp_path,monkeypatch,invariant):
    reason={'runtime':'BACKED_RUNTIME_FACTS_DIFFER','reference':'BACKED_IMMUTABLE_IMAGE_REQUIRED',
            'resolution':'BACKED_IMMUTABLE_IMAGE_RESOLUTION_CHANGED'}[invariant]
    original=patch.require
    monkeypatch.setattr(patch,'require',lambda valid,why:None if why==reason else original(valid,why))
    with pytest.raises(pytest.fail.Exception,match='DID NOT RAISE'):
        if invariant=='runtime':test_cached_reference_cannot_accept_changed_runtime_digest(tmp_path,monkeypatch)
        elif invariant=='reference':test_immutable_shape_is_checked_before_cache_lookup(tmp_path,monkeypatch,'mutable:latest')
        else:test_failed_or_foreign_repodbinding_is_never_cached(tmp_path,monkeypatch)


def test_caching_the_environment_has_an_executed_falsifier(tmp_path,monkeypatch):
    original=patch.BackedHost.load_values
    def stale(self):
        if not hasattr(self,'_wrongly_cached_environment'):
            self._wrongly_cached_environment=original(self)
        return self._wrongly_cached_environment
    monkeypatch.setattr(patch.BackedHost,'load_values',stale)
    with pytest.raises(AssertionError):
        test_repeated_exact_image_resolution_is_one_inspect_but_environment_stays_fresh(tmp_path,monkeypatch)


def test_cross_instance_image_cache_has_an_executed_falsifier(tmp_path,monkeypatch):
    shared={}
    def get(_self):return shared
    def put(_self,value):shared.update(value)
    monkeypatch.setattr(patch.BackedHost,'_immutable_runtime_ids',property(get,put),raising=False)
    with pytest.raises(AssertionError):
        test_next_host_instance_resolves_the_same_reference_fresh(tmp_path,monkeypatch)


def backed_host():
    host=fixture.Host()
    host.state.update(archive_mode='on',archive_command='/canonical/archive %p %f')
    host.request['predecessor']['postgres']={'command':['postgres','-c','archive_mode=on',
        '-c','archive_command=/canonical/archive %p %f']}
    host.load_values=lambda:{'SENTINEL_LOCAL_PAPER_ACCOUNT_ID':'PAPER-Z',
        'SENTINEL_LOCAL_PAPER_BACKUP_POLICY':'REQUIRED_V1'}
    return host


def test_backed_snapshot_accepts_only_preserved_archive_on_configuration():
    host=backed_host()
    assert fixture.evidence.snapshot(host)['archive_mode']=='on'


@pytest.mark.parametrize('key,value',[('archive_mode','off'),('archive_command','foreign'),
                                    ('fsync','off'),('full_page_writes','off')])
def test_backed_snapshot_refuses_durability_changes(key,value):
    host=backed_host();host.state[key]=value
    with pytest.raises(fixture.model.DeliveryRefused):fixture.evidence.snapshot(host)


def test_legacy_archive_off_mode_does_not_inherit_backed_permissions():
    host=fixture.Host();host.state['archive_mode']='on'
    with pytest.raises(fixture.model.DeliveryRefused):fixture.evidence.snapshot(host)


def test_application_validation_does_not_query_or_run_a_restore(monkeypatch):
    from sentinel_local_delivery.host import Host
    monkeypatch.setattr(Host,'verify_candidate',lambda self:{'source':'qualified'})
    host=object.__new__(patch.BackedHost)
    host.sql=lambda *_args:pytest.fail('application validation queried recovery evidence')
    host.run=lambda *_args,**_kwargs:pytest.fail('application validation launched extra work')
    assert host.verify_candidate()=={'source':'qualified'}


def test_reintroducing_image_specific_restore_gate_is_detected(monkeypatch):
    monkeypatch.setattr(patch.BackedHost,'verify_candidate',lambda self:self.sql('RESTORE_DRILL'))
    with pytest.raises(pytest.fail.Exception,match='queried recovery evidence'):
        test_application_validation_does_not_query_or_run_a_restore(monkeypatch)


@pytest.mark.parametrize('fault',[None,'state','receipt','runtime','proof','stage',
    'issuer_count','issuer_hash','issuer_shape','issuer_boolean','issuer_missing'])
def test_retained_predecessor_proof_requires_exact_unchanged_subject(tmp_path,monkeypatch,fault):
    from types import SimpleNamespace
    prior=tmp_path/'prior';prior.mkdir()
    path=prior/'receipt.json'
    record=dict(stage='VERIFIED',artifacts=dict(preserved={'book':'same'},
        canonical_proof={'book':'verified'},successor_proof_sha256=patch.digest({'book':'verified'})))
    if fault=='proof':record['artifacts']['successor_proof_sha256']='foreign'
    if fault=='stage':record['stage']='SHADOW_STARTED'
    path.write_text(json.dumps(record))
    old=dict(commit='1'*40,image='sha256:'+'a'*64)
    built=dict(predecessor_receipt=dict(path=str(path),sha256=patch.sha256_file(path)))
    (tmp_path/'build.json').write_text(json.dumps(built))
    if fault=='receipt':path.write_text(path.read_text()+' ')
    monkeypatch.setattr(patch,'Journal',lambda folder:SimpleNamespace(
        request={'candidate':dict(old,image='foreign') if fault=='runtime' else old},read=lambda:record))
    host=object.__new__(patch.BackedHost)
    host.operation_dir=tmp_path;host.predecessor_receipt=path;host.request={'predecessor':old}
    state={'book':'changed' if fault=='state' else 'same',
        'issuer_evidence':{'count':0,'md5':patch.checks.EMPTY_ISSUER_EVIDENCE_MD5}}
    if fault=='issuer_count':state['issuer_evidence']['count']=1
    elif fault=='issuer_hash':state['issuer_evidence']['md5']='a'*32
    elif fault=='issuer_shape':state['issuer_evidence']['extra']='unbound'
    elif fault=='issuer_boolean':state['issuer_evidence']['count']=False
    elif fault=='issuer_missing':state.pop('issuer_evidence')
    if fault in {'receipt','runtime','proof','stage'}:
        with pytest.raises(patch.DeliveryRefused):host.predecessor_canonical_proof(state)
    else:
        missing_proof=fault=='state' or (isinstance(fault,str) and fault.startswith('issuer_'))
        assert host.predecessor_canonical_proof(state)==(None if missing_proof else {'book':'verified'})


def test_removed_retained_predecessor_anchor_guard_is_detected(tmp_path,monkeypatch):
    original=patch.require
    monkeypatch.setattr(patch,'require',lambda ok,reason:
        None if reason=='BACKED_PREDECESSOR_ANCHOR_CHANGED' else original(ok,reason))
    with pytest.raises(pytest.fail.Exception,match='DID NOT RAISE'):
        test_retained_predecessor_proof_requires_exact_unchanged_subject(tmp_path,monkeypatch,'receipt')


def test_legacy_empty_issuer_bridge_has_a_falsifier(tmp_path,monkeypatch):
    source=textwrap.dedent(inspect.getsource(patch.BackedHost.predecessor_canonical_proof))
    needle="type(issuer['count']) is int and issuer['count']==0"
    assert source.count(needle)==1
    namespace={}
    exec(compile(source.replace(needle,"type(issuer['count']) is int"),
        'missing-empty-issuer-bridge-guard','exec'),vars(patch),namespace)
    monkeypatch.setattr(patch.BackedHost,'predecessor_canonical_proof',namespace['predecessor_canonical_proof'])
    with pytest.raises(AssertionError):
        test_retained_predecessor_proof_requires_exact_unchanged_subject(
            tmp_path,monkeypatch,'issuer_count')


@pytest.mark.parametrize('changed',[False,True])
def test_current_receipts_preserve_their_full_nonempty_issuer_snapshot(tmp_path,monkeypatch,changed):
    from types import SimpleNamespace
    prior=tmp_path/'prior';prior.mkdir()
    path=prior/'receipt.json'
    state={'book':'same','issuer_evidence':{'count':2,'md5':'a'*32}}
    record=dict(stage='VERIFIED',artifacts=dict(preserved=deepcopy(state),
        canonical_proof={'book':'verified'},successor_proof_sha256=patch.digest({'book':'verified'})))
    path.write_text(json.dumps(record))
    old=dict(commit='1'*40,image='sha256:'+'a'*64)
    built=dict(predecessor_receipt=dict(path=str(path),sha256=patch.sha256_file(path)))
    (tmp_path/'build.json').write_text(json.dumps(built))
    monkeypatch.setattr(patch,'Journal',lambda _folder:SimpleNamespace(
        request={'candidate':old},read=lambda:record))
    host=object.__new__(patch.BackedHost)
    host.operation_dir=tmp_path;host.predecessor_receipt=path;host.request={'predecessor':old}
    if changed:state['issuer_evidence']['md5']='b'*32
    assert host.predecessor_canonical_proof(state)==(None if changed else {'book':'verified'})


@pytest.mark.parametrize('mode,fault', [
    ('PRE_OPEN',None), ('POST_TRADE',None), ('PRE_OPEN','routed-program'), ('PRE_OPEN','unreviewed-program'),
    ('PRE_OPEN','other-field'),
    ('POST_TRADE','other-mode'), ('PRE_OPEN','reader'), ('PRE_OPEN','started'),
    ('POST_TRADE','proof-shape'), ('POST_TRADE','proof-digest'),
    ('POST_TRADE','old-malformed'), ('POST_TRADE','current-malformed'),
    ('PRE_OPEN','overlap'), ('PRE_OPEN','moved'), ('PRE_OPEN','missing-witness'),
])
def test_issuer_only_change_uses_reviewed_same_mode_verified_predecessor(tmp_path,monkeypatch,mode,fault):
    from tests.scripts.test_sentinel_local_delivery_coordinator import request

    prior=tmp_path/'prior';prior.mkdir()
    selected=request(prior)
    selected['handoff_mode']=mode
    files=selected['qualification']['source_files']
    files['sentinel/execution/authority_gate.py']='c'*64
    monkeypatch.setattr(patch,'_REVIEWED_CANONICAL_RUNTIME_MAPS',{patch.digest(files)})
    files['scripts/sentinel_local_delivery/coordinator.py']=patch._REVIEWED_CANONICAL_COORDINATOR
    if fault=='routed-program':
        # The exact routed predecessor is an archived qualification, independent
        # of the currently checked-out implementation of the proof.
        files.update(zip(patch._CANONICAL_PROGRAM_FILES,(
            '4c74570ef82d1c5022d9d947ae9f4179139cfa857c16abc6ab260cdfdf4c38d5',
            'c56aefa4c013c0bdd81bd7cfafc97d694a894616581962c34e1abd498533c840')))
    elif fault=='unreviewed-program':
        files.update({name:'c'*64 for name in patch._CANONICAL_PROGRAM_FILES})
    else:
        files.update(zip(patch._CANONICAL_PROGRAM_FILES,(
            '8186821a440ab620b7da37ba43196174a69aeff9594a13d0026b641df548847e',
            'b1b600232d364a3b7072419834d85cc7519db2e154512c60e19e98d4ff49285d')))
    if fault=='reader':files['sentinel/execution/authority_gate.py']='f'*64
    patch.cli.write_new(prior/'request.json',selected)
    journal=patch.Journal(prior)
    state=dict(book='same',plan={'plan_id':'bound-plan'},issuer_evidence={'count':14,'md5':'a'*32})
    preserved=dict(state,issuer_evidence={'count':13,'md5':'b'*32})
    if fault=='old-malformed':preserved['issuer_evidence']['count']=True
    if fault=='current-malformed':state['issuer_evidence']['count']=True
    if fault=='other-field':state['book']='changed'
    proof=dict(plan='bound-plan',transaction_read_only=True)
    if mode=='POST_TRADE' and fault!='proof-shape':proof['settled_native_positions']={}
    journal.advance('NEW','PREFLIGHT_PASS',preserved=preserved,canonical_proof=proof,
        successor_proof_sha256='f'*64 if fault=='proof-digest' else patch.digest(proof))
    for before,after in zip(journal.stages[1:],journal.stages[2:]):
        if after=='VERIFIED' and fault=='started':break
        journal.advance(before,after)
    path=prior/'receipt.json'
    (tmp_path/'build.json').write_text(json.dumps(dict(predecessor_receipt=dict(
        path=str(path),sha256=patch.sha256_file(path)))))
    host=object.__new__(patch.BackedHost)
    host.operation_dir=tmp_path;host.predecessor_receipt=path
    host.request=dict(schema=patch.SCHEMA,predecessor=selected['candidate'],
        handoff_mode='PRE_OPEN' if fault=='other-mode' else mode)
    calls=[]
    def read(statement):
        calls.append(statement)
        if fault=='missing-witness':return None
        observed=dict(state['issuer_evidence'],lineage_overlap=fault=='overlap')
        if fault=='moved':observed['md5']='c'*32
        return observed
    host.sql=read
    if fault=='proof-digest':
        with pytest.raises(patch.DeliveryRefused,match='CANONICAL_PROOF_CHANGED'):
            host.predecessor_canonical_proof(state)
    else:
        assert host.predecessor_canonical_proof(state)==(proof if fault in {None,'routed-program'} else None)
    assert calls==([patch.checks.ISSUER_LINEAGE_SQL]
        if fault in {None,'routed-program','overlap','moved','missing-witness','proof-digest'} else [])


def test_issuer_lineage_guard_removal_is_detected(tmp_path,monkeypatch):
    source=textwrap.dedent(inspect.getsource(patch.BackedHost._issuer_only_change))
    source=source.replace("observed.get('lineage_overlap') is False",'True').replace(
        'dict(issuer,lineage_overlap=False)',"dict(issuer,lineage_overlap=observed['lineage_overlap'])")
    namespace={}
    exec(compile(source,'missing-current-issuer-lineage-guard','exec'),vars(patch),namespace)
    monkeypatch.setattr(patch.BackedHost,'_issuer_only_change',namespace['_issuer_only_change'])
    with pytest.raises(AssertionError):
        test_issuer_only_change_uses_reviewed_same_mode_verified_predecessor(tmp_path,monkeypatch,'PRE_OPEN','overlap')


def test_issuer_prior_reader_guard_removal_is_detected(tmp_path,monkeypatch):
    source=textwrap.dedent(inspect.getsource(patch.BackedHost._issuer_only_change))
    needle='digest(runtime_files) not in _REVIEWED_CANONICAL_RUNTIME_MAPS'
    assert source.count(needle)==1
    namespace={}
    exec(compile(source.replace(needle,'False'),'missing-prior-runtime-guard','exec'),vars(patch),namespace)
    monkeypatch.setattr(patch.BackedHost,'_issuer_only_change',namespace['_issuer_only_change'])
    with pytest.raises(AssertionError):
        test_issuer_only_change_uses_reviewed_same_mode_verified_predecessor(tmp_path,monkeypatch,'PRE_OPEN','reader')


def test_postgres_archive_off_cannot_become_a_backed_baseline():
    data={'Mounts':[{'Destination':'/var/lib/postgresql/data','Type':'volume',
        'Name':'sentinel_sentinel_pgdata','Source':'/private/owned'}],
        'State':{'Running':True,'StartedAt':'original'},'Id':'container','Image':'postgres',
        'Config':{'Cmd':['postgres','-c','archive_mode=off']}}
    with pytest.raises(patch.DeliveryRefused,match='ARCHIVE_OFF'):
        patch.postgres_facts(data)


def postgres_identity():
    return dict(container='original-container',image='original-image',
        started='2026-01-01T00:00:00Z',volume='sentinel_sentinel_pgdata',
        source='/original/volume',command=['postgres','-c','archive_mode=on'])


def test_final_observation_can_record_a_new_process_start_without_rewriting_preflight():
    before=postgres_identity();after=dict(before,started='2026-01-02T00:00:00Z')
    patch.require_same_postgres_storage(before,after)
    assert before['started']=='2026-01-01T00:00:00Z'


@pytest.mark.parametrize('key', ['container','image','volume','source','command'])
def test_restart_observation_refuses_replacement_database_or_configuration(key):
    before=postgres_identity();after=dict(before,started='2026-01-02T00:00:00Z')
    after[key]='foreign'
    with pytest.raises(patch.DeliveryRefused,match='STORAGE_CHANGED'):
        patch.require_same_postgres_storage(before,after)


@pytest.mark.parametrize('started', ['2025-01-01T00:00:00Z','2099-01-01T00:00:00Z',
                                   '2026-01-02T00:00:00'])
def test_restart_observation_refuses_backwards_future_or_unzoned_clock(started):
    with pytest.raises(patch.DeliveryRefused,match='TIME_INVALID'):
        patch.require_same_postgres_storage(postgres_identity(),dict(postgres_identity(),started=started))


def test_restart_storage_guard_has_falsifier(monkeypatch):
    original=patch.require
    monkeypatch.setattr(patch,'require',lambda value,reason:
        None if reason=='BACKED_POSTGRES_STORAGE_CHANGED' else original(value,reason))
    with pytest.raises(pytest.fail.Exception,match='DID NOT RAISE'):
        test_restart_observation_refuses_replacement_database_or_configuration('volume')


@pytest.mark.parametrize('fault',[None,'container','image','volume','source','command','system','backwards'])
def test_completed_baseline_accepts_only_forward_restart_of_exact_database(monkeypatch,fault):
    from types import SimpleNamespace
    before=postgres_identity();after=dict(before,started='2026-01-02T00:00:00Z')
    record=dict(git_commit='1'*40,runtime_image='sha256:'+'a'*64,
        control_generation=7,certificate_sha256='certificate',system='123',postgres=before)
    if fault in {'container','image','volume','source','command'}:after[fault]='foreign'
    if fault=='backwards':after['started']='2025-01-01T00:00:00Z'
    monkeypatch.setattr(patch,'predecessor_witness',lambda *a,**kw:record)
    monkeypatch.setattr(patch.builder,'_inspect',lambda *a,**kw:{'Id':record['runtime_image'],
        'Config':{'Labels':{'org.opencontainers.image.revision':record['git_commit']}}})
    monkeypatch.setattr(patch,'postgres_facts',lambda _:after)
    host=SimpleNamespace(load_values=lambda:dict(SENTINEL_GIT_COMMIT=record['git_commit'],
        SENTINEL_RUNTIME_IMAGE_DIGEST=record['runtime_image']),
        sql=lambda _:dict(system='foreign' if fault=='system' else '123',generation=7,certificate='certificate'),
        container=lambda _:None,
        compose=lambda *a,**kw:SimpleNamespace(stdout=json.dumps({'services':{'sentinel-postgres':{'command':before['command']}}})))
    if fault:
        with pytest.raises(patch.DeliveryRefused):patch.active_baseline('/historical/receipt.json',host)
    else:
        assert patch.active_baseline('/historical/receipt.json',host)['postgres']==after
    assert before['started']=='2026-01-01T00:00:00Z'


def test_completed_baseline_storage_guard_has_falsifier(monkeypatch):
    monkeypatch.setattr(patch,'require_same_postgres_storage',lambda *a:None)
    with pytest.raises(pytest.fail.Exception,match='DID NOT RAISE'):
        test_completed_baseline_accepts_only_forward_restart_of_exact_database(monkeypatch,'volume')


@pytest.mark.parametrize('fault',[None,'container','image','volume','source','command','system','backwards'])
def test_completed_receipt_ancestry_retains_forward_restart_without_storage_replacement(tmp_path,fault):
    from tests.scripts.test_sentinel_backed_predecessor import complete

    root=tmp_path/'source';(root/'.git').mkdir(parents=True)
    activation=root/'artifacts/sentinel/authority/deployments/initial/activation-receipt.json'
    activation.parent.mkdir(parents=True)
    seed=dict(commit='0'*40,image='sha256:'+'0'*64)
    activation.write_text(json.dumps(dict(schema='sentinel.activation-receipt/1',
        operational_ready=True,activation_mode='dual',completed_at='2026-01-01T00:00:00Z',
        git_commit=seed['commit'],runtime_image=seed['image'],control_generation=7,
        certificate_sha256='c'*64)))
    before=postgres_identity();after=dict(before,started='2026-01-02T00:00:00Z')
    if fault in {'container','image','volume','source','command'}:after[fault]='foreign'
    if fault=='backwards':after['started']='2025-01-01T00:00:00Z'

    def completed_link(name,prior,foundation,selected,pg,system):
        operation=tmp_path/name;operation.mkdir()
        candidate=dict(selected,source_identity={k:'e'*64 for k in ('source','wealth','shadow_config')})
        report=dict(commit=candidate['commit'],final=True,source_files_unchanged=True,
                    source_files={'sentinel/module.py':'f'*64})
        qualified=operation/'qualification.json';qualified.write_text(json.dumps(report))
        qualification=dict(report_path=str(qualified),report_sha256=patch.sha256_file(qualified),
            commit=candidate['commit'],passed=True,source_files=report['source_files'])
        request=dict(schema='sentinel.local-paper-delivery/3',operation_id=name,handoff_mode='PRE_OPEN',
            source=str(root),deployment=str(root),predecessor=foundation,candidate=candidate,
            qualification=qualification,allowed_delta=['sentinel/module.py'],created_at='2026-01-02T00:00:00Z')
        built=dict(schema=patch.builder.BUILD_SCHEMA,**candidate,source=str(root),deployment=str(root),
            foundation=foundation,qualification={k:qualification[k] for k in ('report_path','report_sha256')},
            predecessor_receipt=dict(path=str(prior),sha256=patch.sha256_file(prior)))
        return complete(dict(operation=operation,request=request,built=built,pg=pg),
                        artifacts=dict(preserved={'system':system}))

    previous=dict(commit='1'*40,image='sha256:'+'a'*64)
    prior=completed_link('before-restart',activation,dict(seed,postgres=before,system='123'),
                         previous,before,'123')
    successor=dict(commit='2'*40,image='sha256:'+'b'*64)
    receipt=completed_link('after-restart',prior,dict(previous,postgres=after,system='123'),
                           successor,after,'foreign' if fault=='system' else '123')
    if fault:
        with pytest.raises(patch.DeliveryRefused):patch.predecessor_witness(receipt)
    else:assert patch.predecessor_witness(receipt)['postgres']==after
    assert before['started']=='2026-01-01T00:00:00Z'


def test_completed_ancestry_storage_guard_has_falsifier(tmp_path,monkeypatch):
    monkeypatch.setattr(patch,'require_same_postgres_storage',lambda *a:None)
    with pytest.raises(pytest.fail.Exception,match='DID NOT RAISE'):
        test_completed_receipt_ancestry_retains_forward_restart_without_storage_replacement(tmp_path,'volume')


@pytest.mark.parametrize('fault', [None,'not_selected','not_started','financial','native',
                                 'history','image','unhealthy','stopped','oom','restarting'])
def test_started_replacement_requires_each_preservation_boundary(monkeypatch, fault):
    from types import SimpleNamespace
    from sentinel_local_delivery import evidence
    expected=postgres_identity()
    record=dict(unfinished=True,postgres=expected,system='original-system',
        preserved={'book':'original'},native_positions={'A':'7'},notification_history={'old':'record'})
    item=dict(Image='original-image',State=dict(Running=True,Health={'Status':'healthy'},
        OOMKilled=False,Restarting=False))
    host=SimpleNamespace(allow_started_predecessor=True,request={'predecessor':{}},
        containers=lambda names:{name:item for name in names})
    monkeypatch.setattr(evidence,'snapshot',lambda h:{'book':'changed' if fault=='financial' else 'original'})
    monkeypatch.setattr(evidence,'native_positions',lambda *a:{'A':'8' if fault=='native' else '7'})
    def history(*args):patch.require(fault!='history','NOTIFICATION_HISTORY_CHANGED')
    monkeypatch.setattr(evidence,'check_notification_history',history)
    if fault=='not_selected':host.allow_started_predecessor=False
    if fault=='not_started':record['unfinished']=False
    if fault=='image':item['Image']='foreign'
    if fault=='unhealthy':item['State']['Health']['Status']='unhealthy'
    if fault=='stopped':item['State']['Running']=False
    if fault=='oom':item['State']['OOMKilled']=True
    if fault=='restarting':item['State']['Restarting']=True
    if fault is None:
        patch.require_started_state(host,record,{},dict(expected,started='2026-01-02T00:00:00Z'),'original-image')
    else:
        with pytest.raises(patch.DeliveryRefused):
            patch.require_started_state(host,record,{},dict(expected,started='2026-01-02T00:00:00Z'),'original-image')


def test_image_overlay_changes_only_exact_application_selectors(tmp_path):
    image='sha256:'+'a'*64
    path=patch.immutable_image_overlay(tmp_path,image)
    expected={'services':{name:{'image':image,'pull_policy':'never'}
        for name in (*patch.SERVICES,'sentinel','sentinel-authorized-cli')}}
    assert json.loads(path.read_text())==expected
    assert 'sentinel-postgres' not in expected['services']
    assert patch.immutable_image_overlay(tmp_path,image)==path


@pytest.mark.parametrize('image',['mutable:latest','repo@sha256:'+'a'*64,'sha256:'+'a'*63])
def test_image_overlay_refuses_nonlocal_or_mutable_selectors(tmp_path,image):
    with pytest.raises(patch.DeliveryRefused,match='OVERLAY_IMAGE_INVALID'):
        patch.immutable_image_overlay(tmp_path,image)


def test_image_overlay_refuses_changed_retained_bytes(tmp_path):
    image='sha256:'+'a'*64
    path=patch.immutable_image_overlay(tmp_path,image)
    path.write_text('{}')
    with pytest.raises(patch.DeliveryRefused,match='OVERLAY_CHANGED'):
        patch.immutable_image_overlay(tmp_path,image)


def test_image_overlay_refuses_symlink(tmp_path):
    image='sha256:'+'a'*64
    path=patch.immutable_image_overlay(tmp_path,image)
    target=tmp_path/'other';path.rename(target);path.symlink_to(target)
    with pytest.raises(patch.DeliveryRefused,match='OVERLAY_UNSAFE'):
        patch.immutable_image_overlay(tmp_path,image)


def test_image_overlay_tamper_guard_has_a_falsifier(tmp_path,monkeypatch):
    original=patch.require
    monkeypatch.setattr(patch,'require',lambda value,reason:
        None if reason=='BACKED_IMAGE_OVERLAY_CHANGED' else original(value,reason))
    with pytest.raises(pytest.fail.Exception,match='DID NOT RAISE'):
        test_image_overlay_refuses_changed_retained_bytes(tmp_path)


def test_backed_compose_admits_only_the_dispatcher_preview_policy():
    name = 'docker-compose.sentinel-automation.yml'
    original = (b'services:\n  sentinel-alert-dispatcher:\n    environment:\n'
                b'      ALPACA_API_KEY: ""\n      ALPACA_SECRET_KEY: ""\n'
                b'  sentinel-verifier:\n    image: verified\n')
    changed = original.replace(
        b'  sentinel-verifier:', patch._DISPATCHER_PREVIEW_POLICY + b'  sentinel-verifier:')
    assert patch._allowed_compose_change(name, original, changed)
    assert not patch._allowed_compose_change(
        name, original, changed.replace(b'ALPACA_API_KEY: ""', b'ALPACA_API_KEY: injected'))
    assert not patch._allowed_compose_change(
        name, original, changed.replace(b'image: verified', b'image: unverified'))


def test_backed_compose_health_cadence_accepts_only_the_qualified_edge():
    name = 'docker-compose.sentinel-automation.yml'
    candidate = (Path(__file__).resolve().parents[2] / name).read_bytes()
    updated = b'      interval: 30s\n      start_interval: 5s\n'
    parked = updated.replace(b'30s', b'45s')
    quiet = updated.replace(b'30s', b'90s')
    assert candidate.count(quiet) == 5
    previous = candidate.replace(quiet, parked)
    assert patch._allowed_compose_change(name, previous, candidate)
    assert not patch._allowed_compose_change(name, previous, candidate.replace(quiet, parked, 1))
    candidate = previous
    assert candidate.count(parked) == 5
    earlier = candidate.replace(parked, updated)
    assert patch._allowed_compose_change(name, earlier, candidate)
    assert not patch._allowed_compose_change(name, earlier, candidate.replace(parked, updated, 1))
    candidate = earlier
    assert candidate.count(updated) == 5
    predecessor = candidate.replace(updated, b'      interval: 5s\n', 1)
    predecessor = predecessor.replace(updated, b'      interval: 10s\n')
    assert patch._allowed_compose_change(name, predecessor, candidate)
    unrelated = candidate.replace(b'      timeout: 5s\n', b'      timeout: 6s\n', 1)
    assert not patch._allowed_compose_change(name, predecessor, unrelated)
    assert not patch._allowed_compose_change(
        name, predecessor.replace(b'      retries: 2\n', b'      retries: 3\n', 1), candidate)


def test_backed_compose_adds_image_overlay_without_changing_backing(tmp_path):
    host=object.__new__(patch.BackedHost)
    host.source=tmp_path;host.operation_dir=tmp_path
    old='1'*40;new='2'*40;old_image='sha256:'+'a'*64;new_image='sha256:'+'b'*64
    host.request={'predecessor':{'commit':old,'image':old_image},
        'candidate':{'commit':new,'image':new_image}}
    for commit,image in [(old,old_image),(new,new_image)]:
        values={'SENTINEL_GIT_COMMIT':commit,'SENTINEL_RUNTIME_IMAGE_DIGEST':image,
            'SENTINEL_LOCAL_PAPER_IMAGE':image}
        paths=host.compose_paths(values)
        assert paths[:3]==tuple(tmp_path/name for name in patch.COMPOSE)
        assert len(paths)==4
        assert all(item['image']==image for item in json.loads(paths[-1].read_text())['services'].values())
        values['SENTINEL_LOCAL_PAPER_IMAGE']=old_image if image==new_image else new_image
        with pytest.raises(patch.DeliveryRefused,match='SELECTOR_CHANGED'):
            host.compose_paths(values)


def settled_host():
    host=backed_host();host.supports_post_trade=True;host.request['handoff_mode']='POST_TRADE'
    host.state['cycle'].update(state='SUCCEEDED',completed_at='2031-04-22T14:00:00Z',
        last_clean_reconciliation_id='247',failure_code=None,failure_detail=None)
    host.state['reconciliation']={'seq':247,'fingerprint':'original','provenance':'original'}
    return host


def test_post_trade_preserves_a_completed_reconciled_plan():
    host=settled_host()
    assert fixture.evidence.snapshot(host)==host.state
    assert host.calls==[fixture.checks.snapshot_sql('POST_TRADE')]


def successor_host():
    host=settled_host();host.supports_post_trade_successor=True
    host.request['handoff_mode']='POST_TRADE_SUCCESSOR'
    state=host.state;control=state['control'];cycle=state['cycle']
    cycle.update(control_generation=98,plan_id='completed-plan',cycle_id='b'*64,
        historical_state_only=False,certificate_sha256='old-certificate',config_sha256='old-config',
        plan_fingerprint='original-fingerprint',execute_at='2031-04-22T13:31:00Z')
    shared={key:control[key] for key in fixture.evidence._BINDING_KEYS}
    shared.update(decision_session=cycle['decision_session'],effective_session=cycle['effective_session'],
        target_basket={'fictional-security':'7'},target_exposure='0.55',
        rollout_mode=control['rollout_mode'],rollout_version=control['rollout_version'])
    original=dict(shared,plan_id='completed-plan',superseded_by='current-plan',
        rollout_certificate_sha256='old-certificate',created_at='2031-04-22T12:00:00Z')
    active=dict(shared,plan_id='current-plan',superseded_by=None,
        rollout_certificate_sha256=control['certificate_sha256'])
    state['plan']={'plan_id':'current-plan'}
    state['successor']=dict(original_plan=original,current_plan=active,current_cycles=0,current_plans=1,
        current_authority_md5='current-authority',current_projection_md5=None,current_opening_md5=None)
    state['retained_incidents']={'a'*64:dict(event_type='AUTOMATION_OPERATIONAL_RED',severity='CRITICAL',
        ack_state='UNACKNOWLEDGED',payload=dict(reason='WAITING_FOR_LEADER',
            control_generation=control['generation'],broker_outcome_unresolved=0))}
    return host


def test_post_trade_successor_keeps_completed_and_current_authority_distinct():
    host=successor_host()
    assert fixture.evidence.snapshot(host)==host.state
    statement=host.calls[0]
    assert 's.control_generation<c.generation' in statement
    assert 'p.plan_id=original.superseded_by' in statement
    assert 'p.target_basket=original.target_basket' in statement
    assert "'current_cycles'" in statement and "'retained_incidents'" in statement
    assert "interval '15 minutes'" in statement
    for mode in ('PRE_OPEN','POST_TRADE'):
        assert 's.control_generation=c.generation AND s.config_sha256=c.config_sha256' in fixture.checks.snapshot_sql(mode)
        assert "'successor'" not in fixture.checks.snapshot_sql(mode)


@pytest.mark.parametrize('path,value',[
    (('successor','current_cycles'),1),(('successor','current_plans'),2),
    (('successor','current_authority_md5'),None),
    (('successor','current_cycles'),False),(('cycle','control_generation'),99),
    (('cycle','historical_state_only'),True),(('cycle','state'),'FAILED'),
    (('cycle','failure_detail'),'incident'),(('cycle','plan_id'),'foreign'),
    (('successor','original_plan','superseded_by'),'foreign'),
    (('successor','current_plan','superseded_by'),'other'),
    (('successor','current_plan','broker_account_id'),'foreign'),
    (('successor','current_plan','effective_session'),'2031-04-23'),
    (('successor','current_plan','target_basket'),{'fictional-security':'8'}),
    (('successor','current_plan','rollout_certificate_sha256'),'foreign'),
    (('successor','original_plan','rollout_certificate_sha256'),'foreign'),
    (('retained_incidents',),{}),(('reconciliation',),None),
    (('retained_incidents','a'*64,'payload','broker_outcome_unresolved'),False),
    (('inflight',),1),(('jobs_active',),1),(('control','kill_switch_engaged'),True),
])
def test_post_trade_successor_refuses_changed_completed_current_or_idle_subject(path,value):
    host=successor_host();target=host.state
    for key in path[:-1]:target=target[key]
    target[path[-1]]=value
    with pytest.raises(fixture.model.DeliveryRefused):fixture.evidence.snapshot(host)


def test_post_trade_successor_scope_guard_has_an_executed_falsifier(monkeypatch):
    original=fixture.evidence.require
    monkeypatch.setattr(fixture.evidence,'require',lambda ok,reason:
        None if reason=='POST_TRADE_SUCCESSOR_CURRENT_SCOPE_CHANGED' else original(ok,reason))
    with pytest.raises(pytest.fail.Exception,match='DID NOT RAISE'):
        test_post_trade_successor_refuses_changed_completed_current_or_idle_subject(
            ('successor','current_cycles'),1)


@pytest.mark.parametrize('mode,supported,exception',[
    ('POST_TRADE_SUCCESSOR',True,'ImmutableAlertChanged'),
    ('POST_TRADE_SUCCESSOR',True,'ConnectionTimeout'),
    ('POST_TRADE',True,'ImmutableAlertChanged'),
    ('POST_TRADE_SUCCESSOR',False,'ImmutableAlertChanged')])
def test_only_exact_owned_successor_restart_is_an_admissible_predecessor(mode,supported,exception):
    from types import SimpleNamespace
    host=successor_host();host.request['handoff_mode']=mode
    host.supports_post_trade_successor=supported
    host.request['predecessor']['image']='old-image'
    item=dict(Id='owned-worker',Image='old-image',
        State=dict(Running=True,Restarting=True,OOMKilled=False))
    log=('2031-04-22T14:00:00Z Traceback (most recent call last):\n'
         '2031-04-22T14:00:00Z   File "/app/sentinel/automation_runtime.py", line 99, in notify\n'
         '2031-04-22T14:00:00Z   File "/app/sentinel/automation/outbox.py", line 99, in enqueue\n'
         '2031-04-22T14:00:00Z sentinel.automation.model.'+exception+
         ': alert idempotency key was reused with different content')
    host.run=lambda *a,**k:SimpleNamespace(stdout=b'',stderr=log.encode())
    if mode=='POST_TRADE_SUCCESSOR' and supported and exception=='ImmutableAlertChanged':
        assert fixture.evidence.require_successor_worker_restart(host,item)['container']=='owned-worker'
    else:
        with pytest.raises(fixture.model.DeliveryRefused):
            fixture.evidence.require_successor_worker_restart(host,item)


@pytest.mark.parametrize('fault',['message','notify_frame','outbox_frame'])
def test_successor_rejects_same_exception_from_another_message_or_call_path(fault):
    from types import SimpleNamespace
    host=successor_host();host.request['predecessor']['image']='old-image'
    item=dict(Id='owned-worker',Image='old-image',
        State=dict(Running=True,Restarting=True,OOMKilled=False))
    message='alert idempotency key was reused with different content' if fault!='message' else 'different integrity failure'
    lines=['Traceback (most recent call last):']
    if fault!='notify_frame':lines.append('  File "/app/sentinel/automation_runtime.py", line 99, in notify')
    if fault!='outbox_frame':lines.append('  File "/app/sentinel/automation/outbox.py", line 99, in enqueue')
    lines.append('sentinel.automation.model.ImmutableAlertChanged: '+message)
    host.run=lambda *a,**k:SimpleNamespace(stdout=b'',stderr='\n'.join(lines).encode())
    with pytest.raises(fixture.model.DeliveryRefused,match='INCIDENT_NOT_EXACT'):
        fixture.evidence.require_successor_worker_restart(host,item)


def test_successor_probe_validates_old_intent_and_current_canonical_plan_separately():
    code=fixture.checks.SUCCESSOR_CANONICAL
    compile(code,'successor-canonical','exec')
    assert code.count('rolling_runtime.status(')==1 and code.count('authority.rederive_plan(')==1
    assert 'project_original_intent(historical,original_saved)' in code
    assert 'original.superseded_by==plan.plan_id' in code
    assert 'cycle.control_generation<control.generation' in code
    assert 'cycle.execution_close_at>now+timedelta(minutes=15)' in code
    assert 'journal.latest_plan(conn)' in code
    compile(fixture.checks.SUCCESSOR_PANEL,'successor-panel','exec')
    assert "row['key']=='automation_alerts'" in fixture.checks.SUCCESSOR_PANEL
    assert "assert actual==expected['retained_incidents']" in fixture.checks.SUCCESSOR_PANEL
    assert 'operational_ready=False' in fixture.checks.SUCCESSOR_PANEL


def execute_successor_historical_preflight(monkeypatch,program=None):
    """Compose the actual historical body, real ExecutionPlan and real projector."""
    from datetime import datetime,timedelta,timezone
    from decimal import Decimal
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo
    from sentinel.automation import store as automation_store
    from sentinel.execution import journal
    from sentinel.execution.plan import ExecutionPlan
    from sentinel import dual_plan_authority as authority
    now=datetime.now(timezone.utc)
    day=now.astimezone(ZoneInfo('America/New_York')).date()
    binding=dict(deployment_id='owned',broker='alpaca',broker_account_id='PAPER-Z',takeover_epoch=7)
    common=dict(decision_session=day-timedelta(days=1),effective_session=day,
        target_exposure=Decimal('.55'),target_basket={'fictional-security':Decimal('7')},
        rollout_mode='CONTROLLER',**binding)
    original=ExecutionPlan(plan_id='completed-plan',rollout_version=11,
        rollout_certificate_sha256='a'*64,superseded_by='current-plan',**common)
    current=ExecutionPlan(plan_id='current-plan',rollout_version=12,
        rollout_certificate_sha256='b'*64,**common)
    assert 'broker_account_id' not in original.to_dict()
    cycle=SimpleNamespace(cycle_id='b'*64,plan_id=original.plan_id,
        plan_fingerprint=original.fingerprint(),state=SimpleNamespace(value='SUCCEEDED'),
        historical_state_only=False,failure_code=None,failure_detail=None,control_generation=98,
        decision_session=original.decision_session,effective_session=day,
        execute_at=now-timedelta(hours=1),completed_at=now-timedelta(minutes=30),
        execution_close_at=now+timedelta(hours=1),certificate_sha256='a'*64,
        rollout_mode='CONTROLLER',rollout_version=11,**binding)
    control=SimpleNamespace(enabled=True,kill_switch_engaged=False,generation=99,
        rollout_mode='CONTROLLER',rollout_version=12,certificate_sha256='b'*64)
    saved=dict(plan_id=original.plan_id,plan_fingerprint=original.fingerprint(),authority_sha256='c'*64,
        tickers={'fictional-security':'TEST'},broker_observation=dict(completeness='COMPLETE',
            account_identity=dict(broker='alpaca',account_id='PAPER-Z'),
            observed_at=(now-timedelta(hours=2)).isoformat(),
            positions=[dict(instrument=dict(security_id='fictional-security'),quantity='7')]))
    monkeypatch.setattr(automation_store,'load_control',lambda _:control)
    monkeypatch.setattr(automation_store,'load_cycle',lambda *_:cycle)
    monkeypatch.setattr(journal,'load_plan',lambda *a:original)
    monkeypatch.setattr(journal,'latest_plan',lambda _:current)
    monkeypatch.setattr(authority,'load_authority',lambda *a,**k:saved)
    namespace=dict(conn=object(),plan=current,bound=SimpleNamespace(**binding),journal=journal,
        authority=authority,json=json,hashlib=__import__('hashlib'),expected=dict(
            cycle_id=cycle.cycle_id,original_plan=dict(plan_id=original.plan_id,
                created_at=(now-timedelta(minutes=90)).isoformat()),
            original_plan_fingerprint=original.fingerprint()))
    exec(compile(textwrap.dedent(program or fixture.checks._SUCCESSOR_HISTORY),
        'complete-successor-historical-preflight','exec'),namespace)
    return namespace


def test_successor_historical_preflight_composes_real_plan_shape_and_account_bound_intent(monkeypatch):
    result=execute_successor_historical_preflight(monkeypatch)
    intent=result['original_intent']
    assert intent.plan_id=='completed-plan' and intent.legs[0].action=='HOLD'
    assert result['historical_completion']['plan_id']=='completed-plan'
    assert result['historical']['broker_account_id']=='PAPER-Z'


def test_original_nested_deployment_shape_has_an_executed_flat_account_falsifier(monkeypatch):
    program=fixture.checks._SUCCESSOR_HISTORY
    needle='broker=original.broker,broker_account_id=original.broker_account_id,'
    assert program.count(needle)==1
    with pytest.raises(KeyError,match='broker_account_id'):
        execute_successor_historical_preflight(monkeypatch,program.replace(needle,''))


@pytest.mark.parametrize('fault',['adapter','policy','state','completed','reconciliation','wrong_observation','failure'])
def test_post_trade_refuses_unsettled_or_unsupported_handoffs(fault):
    host=settled_host()
    if fault=='adapter':host.supports_post_trade=False
    elif fault=='policy':host.load_values=lambda:{'SENTINEL_LOCAL_PAPER_BACKUP_POLICY':''}
    elif fault=='state':host.state['cycle']['state']='RECONCILING'
    elif fault=='completed':host.state['cycle']['completed_at']=None
    elif fault=='reconciliation':host.state['reconciliation']=None
    elif fault=='wrong_observation':host.state['reconciliation']['seq']=248
    else:host.state['cycle']['failure_code']='UNKNOWN_OUTCOME'
    with pytest.raises(fixture.model.DeliveryRefused):fixture.evidence.snapshot(host)


def test_reconciliation_guard_removal_has_a_falsifier(monkeypatch):
    original=fixture.evidence.require
    monkeypatch.setattr(fixture.evidence,'require',lambda value,reason:
        None if reason=='POST_TRADE_POSITIVE_RECONCILIATION_REQUIRED' else original(value,reason))
    with pytest.raises(pytest.fail.Exception,match='DID NOT RAISE'):
        test_post_trade_refuses_unsettled_or_unsupported_handoffs('wrong_observation')


def ownership_host(tmp_path,*,duplicate=False):
    deployment=tmp_path/'actual-deployment';deployment.mkdir(parents=True)
    retained=tmp_path/'shared-receipt-root';retained.mkdir()
    authority=tmp_path/'shared-authority';authority.mkdir()
    host=object.__new__(patch.BackedHost)
    host.deployment=deployment
    host.predecessor_roots=(retained,deployment,retained,deployment) if duplicate else (retained,)
    host.load_values=lambda:{'SENTINEL_AUTHORITY_ARTIFACTS_DIR':str(authority)}
    return host,retained,authority


def go_lock_path(root):
    return root/'artifacts/sentinel/go-validation/go-validation.lock'


@pytest.mark.parametrize('held_root',['deployment','retained'])
def test_backed_handoff_refuses_actual_or_retained_go_owner_before_yield(tmp_path,held_root):
    import fcntl
    host,retained,authority=ownership_host(tmp_path)
    selected=go_lock_path(host.deployment if held_root=='deployment' else retained)
    selected.parent.mkdir(parents=True)
    yielded=False
    with selected.open('a+') as owner:
        fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with pytest.raises(patch.DeliveryRefused,match='ANOTHER_CANONICAL_OWNER_IS_ACTIVE'):
            with host.owned():yielded=True
    assert yielded is False
    # Refusal also releases earlier authority locks, without yielding ownership.
    for name in ('activation-coordinator.lock','autonomous-deploy.lock'):
        with (authority/name).open('a+') as probe:
            fcntl.flock(probe,fcntl.LOCK_EX|fcntl.LOCK_NB)


def test_backed_handoff_holds_actual_and_retained_go_paths_and_deduplicates_roots(tmp_path):
    import fcntl
    host,retained,authority=ownership_host(tmp_path,duplicate=True)
    with host.owned():
        paths=[go_lock_path(host.deployment),go_lock_path(retained),
            authority/'activation-coordinator.lock',authority/'autonomous-deploy.lock',
            host.deployment/'.local-delivery.lock']
        for path in paths:
            with path.open('a+') as competitor:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(competitor,fcntl.LOCK_EX|fcntl.LOCK_NB)
    for path in paths:
        with path.open('a+') as available:
            fcntl.flock(available,fcntl.LOCK_EX|fcntl.LOCK_NB)


def test_omitting_actual_deployment_go_lock_has_a_real_flock_falsifier(tmp_path,monkeypatch):
    import ast
    tree=ast.parse(textwrap.dedent(inspect.getsource(patch.BackedHost.owned)))
    subjects=[node for node in ast.walk(tree) if isinstance(node,ast.Tuple) and node.elts
        and isinstance(node.elts[0],ast.Attribute) and node.elts[0].attr=='deployment'
        and isinstance(node.elts[0].value,ast.Name) and node.elts[0].value.id=='self'
        and len(node.elts)==2 and isinstance(node.elts[1],ast.Starred)]
    assert len(subjects)==1
    subjects[0].elts=subjects[0].elts[1:]
    supers=[node for node in ast.walk(tree) if isinstance(node,ast.Call)
        and isinstance(node.func,ast.Name) and node.func.id=='super'
        and not node.args and not node.keywords]
    assert len(supers)==1
    supers[0].args=[ast.Name(id='BackedHost',ctx=ast.Load()),ast.Name(id='self',ctx=ast.Load())]
    namespace={}
    exec(compile(ast.fix_missing_locations(tree),'missing-actual-deployment-go-lock','exec'),
        vars(patch),namespace)
    monkeypatch.setattr(patch.BackedHost,'owned',namespace['owned'])
    with pytest.raises(pytest.fail.Exception,match='DID NOT RAISE'):
        test_backed_handoff_refuses_actual_or_retained_go_owner_before_yield(tmp_path,'deployment')
