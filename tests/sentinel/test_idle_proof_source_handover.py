"""The local read-cost repair is one closed, noneconomic source successor."""
import pytest

from sentinel import economic_manifest, runtime_admission as admission, url_selected_source_basis as basis

BASE = '5fcde6074c6838f96bd277217a3f1d97eb8ef084'
CHANGED = {'automation/cycle_material.py', 'automation/store.py', 'panel/cycle_status.py',
           'panel/projection_service.py', 'panel/sources.py', 'url_selected_source_basis.py'}


def test_proof_material_repair_is_closed_and_preserves_financial_identity():
    profile = basis._profile()
    previous = profile['retained_predecessors'][BASE]['files']
    current = admission._source_files(basis.PROFILE.parent)
    released = profile['retained_predecessors']['74017e27b0a3663e4c59051a7c2ba60f1197f3a4']['files']
    assert set(released) - set(previous) == {'automation/cycle_material.py', 'panel/cycle_status.py'}
    assert {name for name in released if released[name] != previous.get(name)} == CHANGED
    assert basis.predecessor_view(current, previous=released) == released
    assert basis.predecessor_view(current, previous=previous) == previous
    assert profile['authority_effect'] == 'NONE'
    assert economic_manifest.identity(schema='sentinel.six-area-operational-proof/1')['sha256'] == (
        '72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6')


@pytest.mark.parametrize('fault', ['changed', 'missing', 'extra'])
def test_unqualified_material_or_status_neighbor_receives_no_compatibility(fault):
    previous = basis._profile()['retained_predecessors'][BASE]['files']
    current = admission._source_files(basis.PROFILE.parent)
    if fault == 'changed':
        current['automation/cycle_material.py'] = 'f' * 64
    elif fault == 'missing':
        current.pop('panel/cycle_status.py')
    else:
        current['unqualified_material.py'] = 'f' * 64
    assert basis.predecessor_view(current, previous=previous) == current
