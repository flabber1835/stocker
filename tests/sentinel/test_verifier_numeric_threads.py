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


def test_removed_openblas_limit_falsifier():
    env = verifier_environment()['environment'].copy()
    del env['OPENBLAS_NUM_THREADS']
    with pytest.raises(AssertionError):
        assert all(env.get(key) == '1' for key in THREADS)
