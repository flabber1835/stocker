"""One sealed observer successor retains every independently pinned release."""
import ast
import hashlib
from pathlib import Path

import pytest

from sentinel import runtime_admission as admission, url_selected_source_basis as basis
from tests.support.retained_source import DEFERRED_READER, retained_source

REVISION = 'e6a0cfb423c1e1e60afe194d3865c40df98450bc'
CLOSURE = '725e93217854edf9c9a9ffc80da345369305771ccf8993173401fc6dc73d0484'
BEFORE = '6f64eb2808da2d783bda9562e1eace8423fed6b42b6b155cfafd1bfbc3cfdedc'
WITNESS = Path(__file__).resolve().parents[1]/'support/authority-reader-e6a0cfb.py.txt'


def test_only_the_two_observer_handoff_methods_and_explicit_record_changed():
    original = WITNESS.read_bytes()
    assert hashlib.sha256(original).hexdigest() == BEFORE
    trees = [ast.parse(raw) for raw in (original, retained_source(DEFERRED_READER, 'panel/authority_reader.py'))]
    imports = next(node for node in trees[1].body if isinstance(node, ast.ImportFrom)
                   and node.module == 'dataclasses')
    assert [item.name for item in imports.names] == ['dataclass', 'replace']
    imports.names = [item for item in imports.names if item.name != 'dataclass']
    record = next(node for node in trees[1].body if isinstance(node, ast.ClassDef)
                  and node.name == '_CoalescedRetry')
    assert [node.target.id for node in record.body if isinstance(node, ast.AnnAssign)] == [
        'attempt_id', 'subject', 'queue_clock', 'queue_at', 'deadline_clock', 'deadline_at', 'work_remaining']
    trees[1].body.remove(record)
    signatures = []
    for tree in trees:
        reader = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Reader')
        changed = [node for node in reader.body if getattr(node, 'name', None) in {'_read_allocated', 'read'}]
        assert len(changed) == 2
        signatures.append([ast.dump(node.args, include_attributes=False) for node in changed])
        reader.body = [node for node in reader.body if node not in changed]
    assert signatures[0] == signatures[1]
    assert ast.dump(trees[0], include_attributes=False) == ast.dump(trees[1], include_attributes=False)


def test_complete_observer_source_edge_retains_every_prior_release():
    profile = basis._profile()
    previous = profile['retained_predecessors'][REVISION]['files']
    assert len(previous) == 540 and admission.source_closure(previous) == CLOSURE
    assert previous['panel/authority_reader.py'] == BEFORE
    actual = admission._source_files(basis.PROFILE.parent)
    delivered = profile['retained_predecessors'][
        'd552697bac80b7ffd43bf22116ba3e0a52cd84af']['files']
    assert set(delivered) == set(previous)
    assert {name for name in delivered if delivered[name] != previous[name]} == {
        'panel/authority_reader.py', 'url_selected_source_basis.py'}
    assert profile['authority_effect'] == 'NONE'
    assert basis.predecessor_view(actual, previous=previous) == previous
    for revision, record in profile['retained_predecessors'].items():
        assert (len(record['files']), admission.source_closure(record['files'])) == basis.RETAINED_PREDECESSORS[revision]


@pytest.mark.parametrize('name', ['panel/authority_reader.py', 'url_selected_source_basis.py',
    'panel/verification_service.py', 'runtime_admission.py', 'economic_manifest.py'])
@pytest.mark.parametrize('defect', ['missing', 'changed'])
def test_partial_observer_or_changed_neighbor_cannot_borrow_prior_identity(name, defect):
    previous = basis._profile()['retained_predecessors'][REVISION]['files']
    actual = admission._source_files(basis.PROFILE.parent)
    if defect == 'missing':del actual[name]
    else:actual[name] = '0'*64
    assert basis.predecessor_view(actual, previous=previous) is actual
