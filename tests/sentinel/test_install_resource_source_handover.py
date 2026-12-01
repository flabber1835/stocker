"""Resource repairs remain an exact, nonfinancial retained-release successor."""
import inspect

import pytest

from sentinel import runtime_admission as admission, url_selected_source_basis as basis


REVISION = 'bd25f16d5b05d46b6eee385dde5617b3182207c2'
CLOSURE = 'b6bbc0c78d5da1bf26a3ceebd1ef2b26dddee6d6014988847d1ca1c67517b078'
CHANGED = {
    'close_feed_source_basis.py', 'economic_manifest.py', 'feed/action_history.py',
    'feed/action_coverage_material.py', 'panel/projection_service.py',
    'panel/freshness_diagnostics.py', 'url_selected_source_basis.py',
}


@pytest.fixture(scope='module')
def source():
    profile = basis._profile()
    return profile, profile['retained_predecessors'][REVISION]['files'], admission._source_files(basis.PROFILE.parent)


def test_resource_repair_seals_the_complete_package_and_preserves_every_prior_release(source):
    profile, before, actual = source
    assert len(before) == 538 and admission.source_closure(before) == CLOSURE
    assert basis.RETAINED_PREDECESSORS[REVISION] == (538, CLOSURE)
    assert basis.predecessor_view(actual, previous=before) == before
    assert profile['authority_effect'] == 'NONE'
    # Historical maps remain pinned independently by the production checker.
    # Future separately sealed releases can append records without rewriting
    # this regression's installed-release witness or bypassing current bytes.
    assert len(profile['retained_predecessors']) >= 123
    for revision, record in profile['retained_predecessors'].items():
        files = record['files']
        assert (len(files), admission.source_closure(files)) == basis.RETAINED_PREDECESSORS[revision]
        assert basis.predecessor_view(actual, previous=files) == files


@pytest.mark.parametrize('name', sorted(CHANGED | {'runtime_admission.py'}))
@pytest.mark.parametrize('defect', ['changed', 'missing'])
def test_partial_or_neighboring_candidate_cannot_borrow_installed_identity(source, name, defect):
    _, before, actual = source
    changed = dict(actual)
    if defect == 'missing':
        del changed[name]
    else:
        changed[name] = '0' * 64
    assert basis.predecessor_view(changed, previous=before) is changed


def test_extra_source_cannot_borrow_installed_identity(source):
    _, before, actual = source
    changed = {**actual, 'unreviewed_resource_helper.py': '0' * 64}
    assert basis.predecessor_view(changed, previous=before) is changed


def test_removed_complete_package_guard_is_detected(source, monkeypatch):
    original = inspect.getsource(basis.predecessor_views)
    guard = 'if actual != expected:'
    assert original.count(guard) == 1
    namespace = dict(basis.__dict__)
    exec(original.replace(guard, 'if False:'), namespace)
    monkeypatch.setattr(basis, 'predecessor_views', namespace['predecessor_views'])
    with pytest.raises(AssertionError):
        test_partial_or_neighboring_candidate_cannot_borrow_installed_identity(
            source, 'feed/action_coverage_material.py', 'changed')
