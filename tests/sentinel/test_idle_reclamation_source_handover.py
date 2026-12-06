"""One closed operational successor of the actual installed local patch."""
import pytest

from sentinel import economic_manifest, runtime_admission as admission, url_selected_source_basis as basis

BASE = '74017e27b0a3663e4c59051a7c2ba60f1197f3a4'
RELEASE = '9dfd52d1422b10e4a197a237bf6fd30b1853cd9d'
ADDED = {'collector_health.py', 'panel/issuer_status_material.py'}
CHANGED = ADDED | {'execution/issuer_refresh.py', 'execution_collector.py',
                   'shadow_supervisor.py', 'url_selected_source_basis.py'}


def test_local_idle_reclamation_successor_is_exact_and_noneconomic():
    profile = basis._profile()
    previous = profile['retained_predecessors'][BASE]['files']
    released = profile['retained_predecessors'][RELEASE]['files']
    current = admission._source_files(basis.PROFILE.parent)
    assert len(previous) == 550
    assert admission.source_closure(previous) == 'ca665ac0c537bd696af4f2fb587c2ed051f9679c706f584478b001348e346b62'
    assert set(released)-set(previous) == ADDED
    assert {name for name in released if released[name] != previous.get(name)} == CHANGED
    assert basis.predecessor_view(current, previous=released) == released
    assert basis.predecessor_view(current, previous=previous) == previous
    assert profile['authority_effect'] == 'NONE'
    assert economic_manifest.identity(schema='sentinel.six-area-operational-proof/1')['sha256'] == (
        '72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6')


@pytest.mark.parametrize('damage', ['change', 'missing', 'extra'])
def test_unqualified_issuer_or_health_neighbor_cannot_inherit_compatibility(damage):
    previous = basis._profile()['retained_predecessors'][BASE]['files']
    current = admission._source_files(basis.PROFILE.parent)
    if damage == 'change':
        current['panel/issuer_status_material.py'] = 'f'*64
    elif damage == 'missing':
        current.pop('collector_health.py')
    else:
        current['unqualified_health.py'] = 'f'*64
    assert basis.predecessor_view(current, previous=previous) == current
