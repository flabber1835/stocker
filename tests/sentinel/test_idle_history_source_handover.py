"""The installed scheduler may recognize only this exact history-work successor."""
import pytest

from sentinel import economic_manifest, runtime_admission as admission
from sentinel import url_selected_source_basis as basis


PREDECESSOR = '86c41cb978477ae6c74070bcd85f90ce9bc15714'
INSTALLED_HISTORY_RELEASE = '9af3c93f7f7868cb870636ebce17a310b5749f53'
CHANGED = {
    'automation/idle_authority_material.py', 'automation/parked_wait.py',
    'automation_runtime.py', 'url_selected_source_basis.py',
}


def test_history_work_successor_has_only_the_reviewed_delta():
    profile = basis._profile()
    previous = profile['retained_predecessors'][PREDECESSOR]['files']
    released = profile['retained_predecessors'][INSTALLED_HISTORY_RELEASE]['files']
    current = admission._source_files(basis.PROFILE.parent)
    assert set(previous) == set(released)
    assert {name for name in released if released[name] != previous[name]} == CHANGED
    assert basis.predecessor_view(current, previous=released) == released
    assert basis.predecessor_view(current, previous=previous) == previous
    assert profile['authority_effect'] == 'NONE'
    assert economic_manifest.identity(schema='sentinel.six-area-operational-proof/1')['sha256'] == (
        '72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6')


@pytest.mark.parametrize('fault', ['changed', 'missing', 'extra'])
def test_unreviewed_history_reader_has_no_compatibility(fault):
    previous = basis._profile()['retained_predecessors'][PREDECESSOR]['files']
    current = admission._source_files(basis.PROFILE.parent)
    if fault == 'changed':
        current['automation/parked_wait.py'] = 'f' * 64
    elif fault == 'missing':
        current.pop('automation/idle_authority_material.py')
    else:
        current['unreviewed_history_reader.py'] = 'f' * 64
    assert basis.predecessor_view(current, previous=previous) == current
