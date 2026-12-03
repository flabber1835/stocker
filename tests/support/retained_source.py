"""Authenticate original campaign bytes without weakening the current inventory."""
import hashlib
from pathlib import Path

from sentinel import runtime_admission as admission, url_selected_source_basis as basis

SIX_AREA = 'ad334db4ad7a03898b2c99bed84697061b100f07'
OPENING = 'c90e336a934564d499797e57ebf43189d40536e8'
INSTALLED = '53780fbdb64dc6ef0907d9739784105c4d2fa57b'
SAMPLES = Path(__file__).resolve().parents[1]/'fixtures/dec03-retained-source-samples'


def retained_source(revision, name):
    original = basis._profile()['retained_predecessors'][revision]['files']
    actual = admission._source_files(basis.PROFILE.parent)
    assert basis.predecessor_view(actual, previous=original) == original
    sample = SAMPLES/revision/(name+'.txt')
    raw = sample.read_bytes() if sample.exists() else (basis.PROFILE.parent/name).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == original[name], 'retained Git sample changed: '+name
    return raw


def integrated_predecessor(name, raw):
    """Reverse only exact composed bytes or an exact original PR 667 module."""
    sample = SAMPLES/SIX_AREA/(name+'.txt')
    if not sample.exists():
        return raw
    prior = retained_source(SIX_AREA, name)
    current = (basis.PROFILE.parent/name).read_bytes()
    assert raw in (current, prior), 'unreviewed composed source: '+name
    return prior
