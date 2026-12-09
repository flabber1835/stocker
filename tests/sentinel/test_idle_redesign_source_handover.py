"""Qualify exactly the installed predecessor and the idle redesign source."""
import pytest

from sentinel import economic_manifest, runtime_admission as admission
from sentinel import url_selected_source_basis as basis


PREDECESSOR = '9dfd52d1422b10e4a197a237bf6fd30b1853cd9d'
RELEASE = '86c41cb978477ae6c74070bcd85f90ce9bc15714'
ADDED = {
    'alert_wake.py', 'automation/boundary_reservation.py', 'automation/idle_authority_material.py',
    'automation/parked_wait.py', 'panel/display_read_frame.py',
}
CHANGED = ADDED | {
    'alert_service.py', 'automation/outbox.py', 'automation/service.py', 'automation_runtime.py',
    'automation_worker.py', 'execution_collector.py', 'feed/retention.py',
    'panel/composition.py', 'panel/projection_service.py', 'panel/projection_worker.py', 'panel/sources.py',
    'panel/verification_service.py',
    'shadow_supervisor.py', 'url_selected_source_basis.py',
}


def test_redesign_matches_the_qualified_operational_scope():
    profile = basis._profile()
    previous = profile['retained_predecessors'][PREDECESSOR]['files']
    released = profile['retained_predecessors'][RELEASE]['files']
    current = admission._source_files(basis.PROFILE.parent)
    assert len(previous) == 552 and not set(previous)-set(released)
    assert set(released)-set(previous) == ADDED
    assert {name for name in released if released[name] != previous.get(name)} == CHANGED
    assert basis.predecessor_view(current, previous=released) == released
    assert basis.predecessor_view(current, previous=previous) == previous
    assert profile['authority_effect'] == 'NONE'
    assert economic_manifest.identity(schema='sentinel.six-area-operational-proof/1')['sha256'] == (
        '72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6')


@pytest.mark.parametrize('damage', ['changed', 'missing', 'extra'])
def test_unreviewed_scheduler_cannot_inherit_predecessor_compatibility(damage):
    previous = basis._profile()['retained_predecessors'][PREDECESSOR]['files']
    current = admission._source_files(basis.PROFILE.parent)
    if damage == 'changed':
        current['automation/parked_wait.py'] = 'f' * 64
    elif damage == 'missing':
        current.pop('panel/display_read_frame.py')
    else:
        current['unreviewed_idle_reader.py'] = 'f' * 64
    assert basis.predecessor_view(current, previous=previous) == current
