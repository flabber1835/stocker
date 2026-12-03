"""The opening repair preserves every historical inventory and financial guard."""
import ast
import hashlib
import json
from pathlib import Path

import pytest

from sentinel import economic_manifest, runtime_admission as admission, url_selected_source_basis as basis
from tests.support.retained_source import OPENING, retained_source

BASE = '53780fbdb64dc6ef0907d9739784105c4d2fa57b'
WITNESS = Path(__file__).resolve().parents[1]/'fixtures/dec03-opening-source-witness.json'
BASE_SOURCES = WITNESS.with_name('dec03-opening-base-sources')


def test_complete_opening_repair_edge_and_all_retained_inventories():
    profile = basis._profile()
    previous = profile['retained_predecessors'][BASE]['files']
    actual = admission._source_files(basis.PROFILE.parent)
    current = profile['retained_predecessors'][OPENING]['files']
    witness = json.loads(WITNESS.read_bytes())
    assert len(previous) == len(current) == 542
    assert admission.source_closure(previous) == witness['source_sha256']
    assert {name for name in current if current[name] != previous[name]} == {
        *witness['modules'], 'url_selected_source_basis.py'}
    assert basis.predecessor_view(actual, previous=current) == current
    assert basis.predecessor_view(actual, previous=previous) == previous
    for revision, record in profile['retained_predecessors'].items():
        assert (len(record['files']), admission.source_closure(record['files'])) == basis.RETAINED_PREDECESSORS[revision]
    assert economic_manifest.identity(schema='sentinel.dec03-opening-economic-proof/1')['sha256'] == (
        '72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6')


def _assert_unchanged_definitions(name, record, candidate):
    original = (BASE_SOURCES/(name+'.txt')).read_bytes()
    assert hashlib.sha256(original).hexdigest() == record['before_sha256']
    trees = [ast.parse(raw) for raw in (original, candidate)]
    for tree in trees:
        tree.body = [node for node in tree.body if getattr(node, 'name', None) not in record['changed_definitions']]
    # AST debug formatting differs between Python versions; both inputs use this interpreter.
    assert ast.dump(trees[0], include_attributes=False) == ast.dump(trees[1], include_attributes=False)


def test_only_documented_reference_assembly_and_dated_progress_definitions_changed():
    witness = json.loads(WITNESS.read_bytes())
    previous = basis._profile()['retained_predecessors'][BASE]['files']
    for name, record in witness['modules'].items():
        assert previous[name] == record['before_sha256']
        _assert_unchanged_definitions(name, record, retained_source(OPENING, name))


@pytest.mark.parametrize('name', ['execution/feed_inputs.py', 'execution/protected_limits.py', 'panel/render.py'])
def test_undocumented_definition_change_is_rejected(name):
    record = json.loads(WITNESS.read_bytes())['modules'][name]
    candidate = retained_source(OPENING, name)+b'\n_UNDOCUMENTED_SOURCE_CHANGE = True\n'
    with pytest.raises(AssertionError):
        _assert_unchanged_definitions(name, record, candidate)


def test_removed_definition_comparison_is_detected(monkeypatch):
    monkeypatch.setitem(test_undocumented_definition_change_is_rejected.__globals__,
                        '_assert_unchanged_definitions', lambda *_: None)
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_undocumented_definition_change_is_rejected('execution/feed_inputs.py')


@pytest.mark.parametrize('defect', ['changed', 'missing'])
def test_every_module_is_required_before_borrowing_prior_source_identity(defect, monkeypatch):
    profile = basis._profile()
    previous = profile['retained_predecessors'][BASE]['files']
    actual = admission._source_files(basis.PROFILE.parent)
    monkeypatch.setattr(basis, '_profile', lambda: profile)
    for name in actual:
        changed = dict(actual)
        if defect == 'missing':
            del changed[name]
        else:
            changed[name] = '0'*64
        assert basis.predecessor_view(changed, previous=previous) is changed
