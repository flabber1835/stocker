"""Opening repairs preserve only the exact independently verified PAPER release."""
import inspect

import pytest

from sentinel import runtime_admission as admission, url_selected_source_basis as basis

REVISION = '8c99a398c611d55bf61f79b1454ea7aeb2f8ed3a'
CLOSURE = '09ed636ab71dd74d1f1af459df15d6119b3138749f480e6a768f6a6998d67bc5'
CHANGED = {'execution/retired_unsent.py', 'opening_prewarm.py', 'shadow_supervisor.py',
           'panel/delivery.py', 'panel/presentation.py', 'panel/sources.py',
           'panel/readiness_handoff.py',
           'url_selected_source_basis.py'}


@pytest.fixture(scope='module')
def source():
    profile = basis._profile()
    return profile, profile['retained_predecessors'][REVISION]['files'], admission._source_files(basis.PROFILE.parent)


def test_opening_repair_preserves_complete_installed_release_and_all_prior_inventories(source):
    profile, before, actual = source
    assert len(before) == 540 and admission.source_closure(before) == CLOSURE
    assert basis.RETAINED_PREDECESSORS[REVISION] == (540, CLOSURE)
    assert profile['authority_effect'] == 'NONE'
    assert basis.predecessor_view(actual, previous=before) == before
    for revision, record in profile['retained_predecessors'].items():
        assert (len(record['files']), admission.source_closure(record['files'])) == basis.RETAINED_PREDECESSORS[revision]


@pytest.mark.parametrize('name', sorted(CHANGED | {'runtime_admission.py'}))
@pytest.mark.parametrize('defect', ['changed', 'missing'])
def test_partial_or_neighboring_candidate_cannot_borrow_opening_identity(source, name, defect):
    _, before, actual = source
    changed = dict(actual)
    if defect == 'missing':
        del changed[name]
    else:
        changed[name] = '0' * 64
    assert basis.predecessor_view(changed, previous=before) is changed


def test_extra_module_cannot_borrow_opening_identity(source):
    _, before, actual = source
    changed = {**actual, 'unreviewed_opening_helper.py': '0' * 64}
    assert basis.predecessor_view(changed, previous=before) is changed


def test_complete_package_guard_omission_is_detected(source, monkeypatch):
    original = inspect.getsource(basis.predecessor_views)
    guard = 'if actual != expected:'
    assert original.count(guard) == 1
    scope = dict(basis.__dict__)
    exec(original.replace(guard, 'if False:'), scope)
    monkeypatch.setattr(basis, 'predecessor_views', scope['predecessor_views'])
    with pytest.raises(AssertionError):
        test_partial_or_neighboring_candidate_cannot_borrow_opening_identity(source, 'opening_prewarm.py', 'changed')
