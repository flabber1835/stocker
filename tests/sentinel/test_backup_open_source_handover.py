"""Presentation repairs preserve the installed release and financial identity."""
import hashlib
import json

import pytest

from sentinel import economic_manifest, runtime_admission as admission, url_selected_source_basis as basis


BASE = 'e3358c76e7d8f5645b8e04e6203844d1f0b88fd8'
RELEASE = 'e4ce75c6ea405d54bec7baf9171a5399c5bc0959'
CHANGED = {'panel/model.py', 'panel/presentation.py', 'panel/retry_status.py',
           'url_selected_source_basis.py'}


def test_backup_open_repairs_preserve_every_installed_and_historical_source():
    profile = basis._profile()
    previous = profile['retained_predecessors'][BASE]['files']
    current = admission._source_files(basis.PROFILE.parent)
    assert len(previous) == 542 and admission.source_closure(previous) == (
        'b7c89843af71abfa45202fddc2e3a821d2a9b5e75641f0ab75fecd1a2f954ad3')
    released = profile['retained_predecessors'][RELEASE]['files']
    assert set(released) == set(previous)
    assert {name for name in released if released[name] != previous[name]} == CHANGED
    assert basis.predecessor_view(current, previous=released) == released
    assert basis.predecessor_view(current, previous=previous) == previous
    # Later release entries are outside this historically pinned inventory.
    retained = {key: value for key, value in profile['retained_predecessors'].items()
                if key not in {BASE, RELEASE, basis.ALPACA_EVIDENCE_PREDECESSOR_REVISION,
                               basis.CASH_SCHEDULER_PREDECESSOR_REVISION,
                               basis.CASH_PROOF_STORAGE_PREDECESSOR_REVISION,
                               basis.OMITTED_FEE_PREDECESSOR_REVISION,
                               '777b52872f78e8846b000e7bd66805ed353fdbff',
                               'dc029c3b915e6c5ba8691c833881b7f2b92529ae',
                               'b7f3f1f137a01933ef84231c9c09e67b648bfed0',
                               '5fcde6074c6838f96bd277217a3f1d97eb8ef084',
                               '74017e27b0a3663e4c59051a7c2ba60f1197f3a4',
                               '9dfd52d1422b10e4a197a237bf6fd30b1853cd9d',
                               '86c41cb978477ae6c74070bcd85f90ce9bc15714',
                               '9af3c93f7f7868cb870636ebce17a310b5749f53',
                               '64d530cc869d5760fbbbe2a1e94c866670cf4db8',
                               '08f4ac78bad0e577a25f9ea725c238045bd061d2',
                               '3efbd383115b868c8321b78c8a8ef0238a3c7e15',
                               '5a566dbb97e4d213512e6f78ae5586c9f86f7e5a',
                               '3eb0452900805ad2857f158dbe74ff10f09cf421'}}
    assert len(retained) == 136 and profile['authority_effect'] == 'NONE'
    raw = json.dumps(retained, sort_keys=True, separators=(',', ':')).encode()
    assert hashlib.sha256(raw).hexdigest() == (
        '1b0f7cf16fbcc9e2c34fb338c7600a4fbc5a189b8e23e1d54f82f5e4b0ac14c0')
    assert economic_manifest.identity(schema='sentinel.six-area-operational-proof/1')['sha256'] == (
        '72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6')


@pytest.mark.parametrize('fault', ['changed', 'missing', 'extra'])
def test_unsealed_backup_or_opening_neighbor_cannot_borrow_release_authority(fault):
    previous = basis._profile()['retained_predecessors'][BASE]['files']
    current = admission._source_files(basis.PROFILE.parent)
    if fault == 'changed':
        current['panel/retry_status.py'] = 'f'*64
    elif fault == 'missing':
        current.pop('panel/model.py')
    else:
        current['unqualified.py'] = 'f'*64
    assert basis.predecessor_view(current, previous=previous) == current
