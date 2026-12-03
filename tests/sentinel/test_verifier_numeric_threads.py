"""Exercise real numeric imports under the verifier's declared worker limits."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(os.environ.get('SENTINEL_REPO_ROOT') or Path(__file__).resolve().parents[2])
THREADS = ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS')


def verifier_environment():
    return yaml.safe_load((ROOT/'docker-compose.sentinel-automation.yml').read_text())['services']['sentinel-verifier']


def test_numeric_limits_are_owned_by_verifier_without_increasing_its_envelope():
    service = verifier_environment()
    assert service['cpus'] == .5 and service['mem_limit'] == '1g'
    assert {key: service['environment'][key] for key in THREADS} == dict.fromkeys(THREADS, '1')


def test_automation_numeric_child_inherits_limits_without_increasing_its_envelope(monkeypatch):
    service = yaml.safe_load((ROOT/'docker-compose.sentinel-automation.yml').read_text())['services']['sentinel-automation']
    assert service['cpus'] == 2.0 and service['mem_limit'] == '2g'
    assert {key: service['environment'][key] for key in THREADS} == dict.fromkeys(THREADS, '1')
    monkeypatch.setattr(sys.modules[__name__], 'verifier_environment', lambda: service)
    test_spawned_numeric_worker_inherits_limits_and_preserves_exact_arithmetic()


def test_spawned_numeric_worker_inherits_limits_and_preserves_exact_arithmetic():
    if sys.platform != 'linux':
        pytest.skip('native Linux thread ownership is measured in the required CI image')
    env = dict(os.environ, **{key: verifier_environment()['environment'][key] for key in THREADS})
    code = '''
import json, os
from pathlib import Path
import numpy as np
a = np.arange(4096, dtype=np.float64).reshape(64, 64)
b = np.eye(64, dtype=np.float64) * 2
assert np.array_equal(a @ b, a * 2)
print(json.dumps({'threads': len(list(Path('/proc/self/task').iterdir())),
                  'sum': int((a @ b).sum())}))
'''
    child = subprocess.run([sys.executable, '-B', '-c', code], env=env, text=True,
                           capture_output=True, timeout=20, check=True)
    assert json.loads(child.stdout) == {'threads': 1, 'sum': 16773120}


def test_oversubscribed_numeric_pool_is_detected_by_actual_worker(monkeypatch):
    service = verifier_environment()
    service['environment'] = dict(service['environment'], **dict.fromkeys(THREADS, '16'))
    monkeypatch.setattr(sys.modules[__name__], 'verifier_environment', lambda: service)
    with pytest.raises(AssertionError):
        test_spawned_numeric_worker_inherits_limits_and_preserves_exact_arithmetic()
