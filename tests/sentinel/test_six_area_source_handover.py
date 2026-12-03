"""Exact operational repairs preserve financial and historical source identity."""
import ast
import hashlib
import json
from pathlib import Path
import sys

from sentinel import economic_manifest, runtime_admission as admission, url_selected_source_basis as basis
from tests.support.opening_predecessor import six_area_predecessor
from tests.support.retained_source import SIX_AREA, retained_source


BASE = '53780fbdb64dc6ef0907d9739784105c4d2fa57b'
BASE_CLOSURE = 'fe6caa44a57ae81a1ff0beaf050255f7e8e19d7075d54a084787a4bceb1fcfef'
WITNESS = Path(__file__).resolve().parents[1]/'fixtures/six-area-source-witness.json'
WITNESS_SHA256 = 'bac803a67568942a48972e1d10f3d0bd56ea0dada3d69a9d310021ee68f44c5c'
DEFINITIONS = {
    'panel/verification_service.py': {'_refresh_readers'},
    'execution/terminal_fill_disagreement.py': {'_decimal', '_instant', '_shape', '_text', '_account',
        '_facts', '_order', '_fill', '_typed_evidence', '_evidence', 'confirmed'},
}


def dump(node):
    options = {'show_empty': True} if sys.version_info >= (3, 13) else {}
    return ast.dump(node, include_attributes=False, **options)


def witness():
    raw = WITNESS.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == WITNESS_SHA256
    return json.loads(raw)


def test_six_area_edge_is_complete_and_keeps_all_historical_inventories():
    profile = basis._profile()
    previous = profile['retained_predecessors'][BASE]['files']
    current = admission._source_files(basis.PROFILE.parent)
    actual = profile['retained_predecessors'][SIX_AREA]['files']
    proof = witness()
    assert len(previous) == len(actual) == 542
    assert admission.source_closure(previous) == proof['source_sha256'] == BASE_CLOSURE
    assert proof['revision'] == BASE and proof['added'] == []
    assert set(actual) == set(previous)
    assert {name for name in actual if actual[name] != previous[name]} == {*DEFINITIONS, basis._SELF}
    assert basis.predecessor_view(current, previous=actual) == actual
    assert basis.predecessor_view(current, previous=previous) == previous
    for revision, record in profile['retained_predecessors'].items():
        assert (len(record['files']), admission.source_closure(record['files'])) == basis.RETAINED_PREDECESSORS[revision]
    assert economic_manifest.identity(schema='sentinel.six-area-operational-proof/1')['sha256'] == (
        proof['economic_sha256']) == '72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6'


def test_only_exact_operational_definitions_and_imports_changed():
    previous = basis._profile()['retained_predecessors'][BASE]['files']
    proof = witness()
    assert set(proof['modules']) == set(DEFINITIONS)
    for path, record in proof['modules'].items():
        current = retained_source(SIX_AREA, path)
        prior = six_area_predecessor(path, current)
        assert hashlib.sha256(prior).hexdigest() == previous[path] == record['before_sha256']
        assert hashlib.sha256(current).hexdigest() == record['after_sha256']
        assert set(record['changed_definitions']) == DEFINITIONS[path]
        for raw, imports in ((prior, record['before_imports']), (current, record['after_imports'])):
            tree = ast.parse(raw)
            assert [dump(node) for node in tree.body
                    if isinstance(node, (ast.Import, ast.ImportFrom))] == imports
            tree.body = [node for node in tree.body if getattr(node, 'name', None) not in DEFINITIONS[path]
                         and not isinstance(node, (ast.Import, ast.ImportFrom))]
            assert hashlib.sha256(dump(tree).encode()).hexdigest() == record['unchanged_ast_sha256']


def test_each_of_542_source_modules_must_match_before_borrowing_predecessor_authority(monkeypatch):
    # Authenticate once, then isolate the complete-map comparison for every
    # mutation. Re-decoding identical historical JSON cannot strengthen it.
    profile = basis._profile()
    previous = profile['retained_predecessors'][BASE]['files']
    actual = admission._source_files(basis.PROFILE.parent)
    assert basis.predecessor_view(actual, previous=previous) == previous
    monkeypatch.setattr(basis, '_profile', lambda: profile)
    for name in actual:
        changed = {**actual, name: '0'*64}
        assert basis.predecessor_view(changed, previous=previous) is changed, name
        missing = {key: value for key, value in actual.items() if key != name}
        assert basis.predecessor_view(missing, previous=previous) is missing, name


def test_historical_reversal_requires_exact_current_bytes():
    for name in {*DEFINITIONS, basis._SELF}:
        current = (basis.PROFILE.parent/name).read_bytes()
        restored = six_area_predecessor(name, current)
        assert hashlib.sha256(restored).hexdigest() == basis._profile()['retained_predecessors'][BASE]['files'][name]
        try:
            six_area_predecessor(name, current+b'\n# unreviewed source\n')
        except AssertionError:
            pass
        else:
            raise AssertionError('unreviewed current bytes reconstructed as historical source: '+name)
