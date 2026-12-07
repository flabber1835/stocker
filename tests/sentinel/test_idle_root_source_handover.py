"""Exact installed-source compatibility, without economic or authority changes."""
import hashlib
import json

import pytest

from sentinel import economic_manifest, runtime_admission as admission, url_selected_source_basis as basis


BASE = '2cb54c540d230a908a8b015bf0154db7e56f04f2'
IDLE_RELEASE = 'e3358c76e7d8f5645b8e04e6203844d1f0b88fd8'
CLOSURE = '1a2b058da54ad5021c793c96e97e3fc6ec99ee16117385734ecb412f5b5dd5bb'
CHANGED = {'automation/store.py', 'panel/projection_service.py', 'panel/read_projection.py',
           'shadow_service.py', 'url_selected_source_basis.py'}


def test_idle_repairs_preserve_installed_source_and_every_prior_history():
    profile = basis._profile()
    previous = profile['retained_predecessors'][BASE]['files']
    assert len(previous) == 542 and admission.source_closure(previous) == CLOSURE
    current = admission._source_files(basis.PROFILE.parent)
    released = profile['retained_predecessors'][IDLE_RELEASE]['files']
    assert set(released) == set(previous)
    assert {name for name in released if released[name] != previous[name]} == CHANGED
    assert basis.predecessor_view(current, previous=released) == released
    assert basis.predecessor_view(current, previous=previous) == previous
    # Later release entries are outside this historically pinned inventory.
    retained = {key:value for key,value in profile['retained_predecessors'].items()
                if key not in {BASE, IDLE_RELEASE, 'e4ce75c6ea405d54bec7baf9171a5399c5bc0959',
                               basis.ALPACA_EVIDENCE_PREDECESSOR_REVISION,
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
    assert len(retained) == 135 and profile['authority_effect'] == 'NONE'
    raw = json.dumps(retained, sort_keys=True, separators=(',', ':')).encode()
    assert hashlib.sha256(raw).hexdigest() == '1735430038d68c27dcff58901e57ab5d55414b8feee1c4018a29b9d2ecc80b77'
    assert economic_manifest.identity(schema='sentinel.six-area-operational-proof/1')['sha256'] == (
        '72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6')


@pytest.mark.parametrize('fault', ['changed', 'missing', 'extra'])
def test_unsealed_idle_neighbor_cannot_inherit_compatibility(fault):
    previous = basis._profile()['retained_predecessors'][BASE]['files']
    current = admission._source_files(basis.PROFILE.parent)
    if fault == 'changed':
        current['panel/projection_service.py'] = 'f'*64
    elif fault == 'missing':
        current.pop('shadow_service.py')
    else:
        current['unqualified.py'] = 'f'*64
    assert basis.predecessor_view(current, previous=previous) == current


CLOSE_BASE = 'e4ce75c6ea405d54bec7baf9171a5399c5bc0959'
CLOSE_CHANGED = {'cli/status.py','feed/retention.py','committed_read.py','feed/writer_schedule.py',
           'panel/projection_service.py','panel/readiness_handoff.py','shadow_service.py',
           'source_publication_wait.py','url_selected_source_basis.py'}


def test_complete_close_repairs_keep_every_previous_inventory_and_economic_identity():
    profile = basis._profile()
    previous = profile['retained_predecessors'][CLOSE_BASE]['files']
    current = admission._source_files(basis.PROFILE.parent)
    released = profile['retained_predecessors'][basis.ALPACA_EVIDENCE_PREDECESSOR_REVISION]['files']
    assert basis.predecessor_view(current, previous=released) == released
    assert len(previous) == len(released) == 542
    assert {name for name in released if released[name] != previous[name]} == CLOSE_CHANGED
    assert basis.predecessor_view(current,previous=previous) == previous
    # Keep the original historical map hash while admitting later releases.
    retained = {key:value for key,value in profile['retained_predecessors'].items()
                if key not in {CLOSE_BASE, basis.ALPACA_EVIDENCE_PREDECESSOR_REVISION,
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
    assert len(retained) == 137 and profile['authority_effect'] == 'NONE'
    raw = json.dumps(retained,sort_keys=True,separators=(',',':')).encode()
    assert hashlib.sha256(raw).hexdigest() == '981952496c267ce82603b455026136b302f41c9382830139009cda80148a3a0d'
    assert economic_manifest.identity(schema='sentinel.six-area-operational-proof/1')['sha256'] == (
        '72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6')


@pytest.mark.parametrize('fault',['changed','missing','extra'])
def test_unsealed_close_neighbor_gets_no_compatibility(fault):
    previous = basis._profile()['retained_predecessors'][CLOSE_BASE]['files']
    current = admission._source_files(basis.PROFILE.parent)
    if fault == 'changed':current['feed/writer_schedule.py'] = 'f'*64
    elif fault == 'missing':current.pop('source_publication_wait.py')
    else:current['unqualified_close.py'] = 'f'*64
    assert basis.predecessor_view(current,previous=previous) == current
