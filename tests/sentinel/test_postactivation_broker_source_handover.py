"""Only the complete repair preserves the independently verified PR 659 source."""
import pytest

from sentinel import runtime_admission as admission, url_selected_source_basis as basis

REVISION = '2a343c5427579464618b0bb622c13dd3aefe311c'
CLOSURE = 'f80efe02712ac1561219a04799eb0db4aeeb7d9668b8af961c3d4fc2e0df4762'


def test_complete_postactivation_repair_preserves_the_installed_inventory():
    profile = basis._profile()
    before = profile['retained_predecessors'][REVISION]['files']
    actual = admission._source_files(basis.PROFILE.parent)
    assert len(before) == 540 and admission.source_closure(before) == CLOSURE
    assert basis.RETAINED_PREDECESSORS[REVISION] == (540, CLOSURE)
    assert profile['authority_effect'] == 'NONE'
    assert basis.predecessor_view(actual, previous=before) == before
    repair = profile['retained_predecessors']['a88a403bfe8fb1a5c3dfa13469c84e190e9183f3']['files']
    assert {name for name in repair if repair.get(name) != before.get(name)} == {
        'execution/retired_unsent.py', 'url_selected_source_basis.py'}


@pytest.mark.parametrize('name', ['execution/retired_unsent.py', 'panel/sources.py',
                                'execution/opening_display.py', 'runtime_admission.py'])
@pytest.mark.parametrize('defect', ['changed', 'missing'])
def test_partial_or_adjacent_source_cannot_borrow_the_installed_identity(name, defect):
    before = basis._profile()['retained_predecessors'][REVISION]['files']
    changed = dict(admission._source_files(basis.PROFILE.parent))
    if defect == 'missing':
        del changed[name]
    else:
        changed[name] = '0' * 64
    assert basis.predecessor_view(changed, previous=before) is changed
