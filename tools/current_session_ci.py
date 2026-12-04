"""Finite explicit-dispatch launcher for the existing manual recovery owner."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import current_session_qualification as owner

LABEL = 'sentinel.current-session-qualification'
MEMORY_BYTES = 2 * 1024**3


def current_claim(source_sha, env=None):
    env = os.environ if env is None else env
    owner.require(env.get('GITHUB_EVENT_NAME') == 'workflow_dispatch'
                  and env.get('SENTINEL_CURRENT_SESSION_CAMPAIGN') == 'current-session',
                  'EXPLICIT_MANUAL_DISPATCH_REQUIRED')
    owner.require(re.fullmatch('[0-9a-f]{40}', source_sha) is not None, 'EXACT_SOURCE_COMMIT_REQUIRED')
    from sentinel.archive_identifiers import PROVIDER
    owner.require(not any(value and name.startswith(('ALPACA_', 'OPENFIGI_', PROVIDER+'_', 'NDL_'))
                          for name, value in env.items()), 'PROVIDER_CREDENTIAL_ENVIRONMENT_FORBIDDEN')
    registry, digest = owner.read_registry()
    status = owner.session_status(datetime.now(timezone.utc))
    return {**registry, **status, 'source_git_sha': source_sha, 'registry_sha256': digest,
            'scenario_sha256': owner.file_sha(ROOT/owner.MODULE, 64*1024),
            'source_inventory_sha256': owner.sha(owner.canonical(source_inventory(ROOT)))}


def memory_events():
    path = Path('/sys/fs/cgroup/memory.events')
    raw = path.read_text()
    owner.require(len(raw) < 65536, 'BOUNDED_MEMORY_EVENTS_REQUIRED')
    return {key: int(value) for key, value in (line.split() for line in raw.splitlines())}


def source_inventory(root):
    return {path.relative_to(root).as_posix(): owner.file_sha(path, 4*1024**2)
            for directory in ('sentinel', 'shared')
            for path in (root/directory).rglob('*.py')}


def inside(output, source_sha):
    claim = current_claim(source_sha)
    owner.write_new(output/'scenario-claim.json', claim)
    if claim['result'] != 'ELIGIBLE_PREOPEN_SESSION':
        owner.write_new(output/'scenario-result.json', claim)
        return claim
    result = {**claim, 'result': 'REFUSED'}
    try:
        # This is the documented frozen-source direct-selector path. The exact
        # scenario owns its isolated PG16 fixture, never an external host DSN.
        inventory = source_inventory(ROOT)
        result['source_inventory_sha256'] = owner.sha(owner.canonical(inventory))
        with tempfile.TemporaryDirectory(prefix='sentinel-current-session-') as temporary:
            frozen = Path(temporary)/'source'
            shutil.copytree(ROOT, frozen, ignore=shutil.ignore_patterns(
                '.git', '__pycache__', '.pytest_cache', 'artifacts', 'sec-filings'))
            owner.require(source_inventory(frozen) == inventory, 'FROZEN_SOURCE_COPY_CHANGED')
            for relative in (owner.MODULE, 'config/current-session-qualification.json'):
                owner.require((ROOT/relative).read_bytes() == (frozen/relative).read_bytes(),
                              'FROZEN_OWNER_COPY_CHANGED')
            environment = {**os.environ, 'SENTINEL_REPO_ROOT': str(frozen),
                'PYTHONPATH': ':'.join((str(frozen), str(frozen/'shared'), '/app', '/app/shared'))}
            with (output/'scenario.log').open('xb') as log:
                child = subprocess.run([sys.executable, '-B', '-m', 'pytest', owner.SELECTOR,
                    '-q', '-ra', '--tb=short', '-p', 'no:cacheprovider',
                    '--junitxml='+str(output/'scenario.xml')], cwd=frozen, env=environment,
                    stdout=log, stderr=subprocess.STDOUT, timeout=3300)
            owner.require(source_inventory(frozen) == inventory == source_inventory(ROOT),
                          'QUALIFIED_SOURCE_CHANGED_DURING_SCENARIO')
            for relative in (owner.MODULE, 'config/current-session-qualification.json'):
                owner.require((ROOT/relative).read_bytes() == (frozen/relative).read_bytes(),
                              'QUALIFIED_OWNER_CHANGED_DURING_SCENARIO')
        owner.require(child.returncode == 0, 'MANUAL_SCENARIO_DID_NOT_PASS')
        result['junit_sha256'] = owner.require_junit(output/'scenario.xml')
        result['log_sha256'] = owner.file_sha(output/'scenario.log', 8*1024**2)
        events = memory_events()
        owner.require(events.get('oom') == 0 and events.get('oom_kill') == 0,
                      'CONTAINER_MEMORY_EXHAUSTED')
        result.update(result='PASS', passed=1, skipped=0, deselected=0)
    except Exception as exc:
        result.update(failure_type=type(exc).__name__, failure_code=str(exc))
    finally:
        try:
            result['memory_events'] = memory_events()
            owner.require(result['memory_events'].get('oom') == 0
                          and result['memory_events'].get('oom_kill') == 0,
                          'CONTAINER_MEMORY_EXHAUSTED')
        except Exception as exc:
            result.update(result='REFUSED', memory_failure=type(exc).__name__)
        owner.write_new(output/'scenario-result.json', result)
    return result


def docker(*args, timeout=60, check=True):
    return subprocess.run(['docker', *args], text=True, capture_output=True,
                          timeout=timeout, check=check)


def owned_container(value, identity, operation, image):
    owner.require(isinstance(value, dict) and re.fullmatch('[0-9a-f]{64}', value.get('Id', ''))
                  and (identity is None or value['Id'] == identity)
                  and value.get('Image') == image
                  and value.get('Config', {}).get('Labels', {}).get(LABEL) == operation,
                  'EXACT_OWNED_CONTAINER_REQUIRED')
    return value['Id']


def host(output, source_sha, image):
    claim = current_claim(source_sha)
    owner.write_new(output/'launch-claim.json', claim)
    if claim['result'] != 'ELIGIBLE_PREOPEN_SESSION':
        owner.write_new(output/'host-result.json', claim)
        return claim
    tested = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()
    owner.require(tested == source_sha, 'EXACT_SOURCE_CHECKOUT_REQUIRED')
    image_data = json.loads(docker('image', 'inspect', image).stdout)[0]
    image_id = image_data['Id']
    owner.require(image_data.get('Config', {}).get('Labels', {}).get('org.opencontainers.image.revision')
                  == source_sha, 'EXACT_SOURCE_IMAGE_REQUIRED')
    operation = uuid.uuid4().hex
    name = 'sentinel-current-session-'+operation
    identity = None
    result = {**claim, 'result': 'REFUSED', 'image_id': image_id, 'operation': operation}
    try:
        created = docker('create', '--name', name, '--label', LABEL+'='+operation,
            '--network', 'none', '--cpus', '1', '--memory', '2g', '--memory-swap', '2g',
            '--pids-limit', '512', '-v', str(ROOT)+':/qualification:ro',
            '-v', str(output.resolve())+':/evidence', '-w', '/qualification',
            '-e', 'PYTHONPATH=/qualification:/qualification/shared:/app:/app/shared',
            '-e', 'SENTINEL_REPO_ROOT=/qualification', '-e', 'GITHUB_EVENT_NAME=workflow_dispatch',
            '-e', 'SENTINEL_CURRENT_SESSION_CAMPAIGN=current-session', '--entrypoint', 'python', image_id,
            '-B', '/qualification/tools/current_session_ci.py', 'inside',
            '--source-sha', source_sha, '--evidence-dir', '/evidence')
        identity = created.stdout.strip()
        value = json.loads(docker('inspect', identity).stdout)[0]
        owned_container(value, identity, operation, image_id)
        # No cached admission or earlier image-build observation authorizes start.
        from scripts.sentinel_local_delivery.memory import admit_compose
        admit_compose({owner.OWNER: {'mem_limit': MEMORY_BYTES}}, owner.OWNER, output/'memory-admission.json')
        child = docker('start', '--attach', identity, timeout=3500, check=False)
        owner.write_new(output/'container-output.json', {'returncode': child.returncode,
            'stdout': child.stdout[-65536:], 'stderr': child.stderr[-65536:]})
        value = json.loads(docker('inspect', identity).stdout)[0]
        owned_container(value, identity, operation, image_id)
        result['container_id'] = identity
        result['container_state'] = value['State']
        owner.write_new(output/'container-state.json', result)
        owner.require(child.returncode == 0 and value['State']['ExitCode'] == 0
                      and not value['State']['OOMKilled'], 'MANUAL_CONTAINER_DID_NOT_PASS')
        scenario = json.loads((output/'scenario-result.json').read_bytes())
        owner.require(scenario.get('result') == 'PASS'
                      and all(scenario.get(key) == value for key, value in owner.EXPECTED.items())
                      and scenario.get('source_git_sha') == source_sha
                      and scenario.get('registry_sha256') == claim['registry_sha256']
                      and scenario.get('scenario_sha256') == claim['scenario_sha256']
                      and scenario.get('source_inventory_sha256') == claim['source_inventory_sha256']
                      and scenario.get('memory_events', {}).get('oom') == 0
                      and scenario.get('memory_events', {}).get('oom_kill') == 0
                      and scenario.get('junit_sha256') == owner.require_junit(output/'scenario.xml')
                      and scenario.get('log_sha256') == owner.file_sha(output/'scenario.log', 8*1024**2),
                      'EXACT_MANUAL_RECEIPT_REQUIRED')
        result.update(result='PASS', scenario=scenario)
    except Exception as exc:
        result.update(failure_type=type(exc).__name__, failure_code=str(exc))
    finally:
        # Recover the operation's exact name if create had an unknown outcome.
        # Inspection/ownership failure never authorizes deleting another object.
        try:
            inspected = docker('inspect', identity or name, check=False)
            if inspected.returncode == 0:
                value = json.loads(inspected.stdout)[0]
                native = owned_container(value, identity, operation, image_id)
                result.setdefault('container_id', native)
                result.setdefault('container_state', value['State'])
                try:
                    owner.write_new(output/'container-before-cleanup.json',
                        {'id': native, 'image': image_id, 'state': value['State'], 'operation': operation})
                except Exception as exc:
                    result.update(result='REFUSED', state_evidence_failure=type(exc).__name__)
                finally:
                    docker('rm', '-f', native)
                result['cleanup'] = 'REMOVED_EXACT_OWNER'
            else:
                result['cleanup'] = 'UNKNOWN'
                owner.require(False, 'OWNED_CONTAINER_ABSENCE_UNPROVEN')
        except Exception as exc:
            result.update(result='REFUSED', cleanup_failure=type(exc).__name__)
        owner.write_new(output/'host-result.json', result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('status', 'host', 'inside'))
    parser.add_argument('--source-sha', required=True)
    parser.add_argument('--evidence-dir', required=True, type=Path)
    parser.add_argument('--image')
    args = parser.parse_args(argv)
    if args.mode == 'status':
        value = current_claim(args.source_sha)
        args.evidence_dir.mkdir()
        owner.write_new(args.evidence_dir/'preflight.json', value)
    elif args.mode == 'host':
        owner.require(bool(args.image), 'EXACT_TEST_IMAGE_REQUIRED')
        value = host(args.evidence_dir, args.source_sha, args.image)
    else:
        value = inside(args.evidence_dir, args.source_sha)
    print(owner.canonical(value).decode(), flush=True)
    return 0 if value['result'] in {'PASS', 'ELIGIBLE_PREOPEN_SESSION'} else 3


if __name__ == '__main__':
    raise SystemExit(main())
