"""Authenticate original campaign bytes without weakening the current inventory."""
import hashlib
from pathlib import Path
from zipfile import ZipFile

from sentinel import runtime_admission as admission, url_selected_source_basis as basis

SIX_AREA = 'ad334db4ad7a03898b2c99bed84697061b100f07'
OPENING = 'c90e336a934564d499797e57ebf43189d40536e8'
INSTALLED = '53780fbdb64dc6ef0907d9739784105c4d2fa57b'
DEC02_OPENING = 'ce075e38845c15c9233798bb3977dea996ebad37'
DEFERRED_READER = 'd552697bac80b7ffd43bf22116ba3e0a52cd84af'
SAMPLES = Path(__file__).resolve().parents[1]/'fixtures/dec03-retained-source-samples.zip'


def sample(revision, name):
    assert SAMPLES.stat().st_size <= 1024*1024, 'historical sample archive exceeds bound'
    with ZipFile(SAMPLES) as archive:
        records = archive.infolist()
        assert len(records) <= 256 and sum(record.file_size for record in records) <= 8*1024*1024
        key = revision+'/'+name+'.txt'
        if key not in archive.namelist():
            return None
        record = archive.getinfo(key)
        assert record.file_size <= 1024*1024
        return archive.read(record)


def retained_source(revision, name):
    original = basis._profile()['retained_predecessors'][revision]['files']
    actual = admission._source_files(basis.PROFILE.parent)
    assert basis.predecessor_view(actual, previous=original) == original
    raw = sample(revision, name)
    if raw is None:
        raw = (basis.PROFILE.parent/name).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == original[name], 'retained Git sample changed: '+name
    return raw


def integrated_predecessor(name, raw):
    """Reverse only exact composed bytes or an exact original PR 667 module."""
    if sample(SIX_AREA, name) is None:
        return raw
    prior = retained_source(SIX_AREA, name)
    current = (basis.PROFILE.parent/name).read_bytes()
    assert raw in (current, prior), 'unreviewed composed source: '+name
    return prior
