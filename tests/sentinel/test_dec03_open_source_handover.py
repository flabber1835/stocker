"""The opening repair preserves every historical inventory and financial guard."""
import ast
import hashlib
import json
from pathlib import Path

import pytest

from sentinel import economic_manifest, runtime_admission as admission, url_selected_source_basis as basis

BASE = '53780fbdb64dc6ef0907d9739784105c4d2fa57b'
WITNESS = Path(__file__).resolve().parents[1]/'fixtures/dec03-opening-source-witness.json'


def test_complete_opening_repair_edge_and_all_retained_inventories():
    profile = basis._profile()
    previous = profile['retained_predecessors'][BASE]['files']
    current = admission._source_files(basis.PROFILE.parent)
    witness = json.loads(WITNESS.read_bytes())
    assert len(previous) == len(current) == 542
    assert admission.source_closure(previous) == witness['source_sha256']
    assert {name for name in current if current[name] != previous[name]} == {
        *witness['modules'], 'url_selected_source_basis.py'}
    assert basis.predecessor_view(current, previous=previous) == previous
    for revision, record in profile['retained_predecessors'].items():
        assert (len(record['files']), admission.source_closure(record['files'])) == basis.RETAINED_PREDECESSORS[revision]
    assert economic_manifest.identity(schema='sentinel.dec03-opening-economic-proof/1')['sha256'] == (
        '72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6')


def test_only_documented_reference_assembly_and_dated_progress_definitions_changed():
    witness = json.loads(WITNESS.read_bytes())
    previous = basis._profile()['retained_predecessors'][BASE]['files']
    for name, record in witness['modules'].items():
        assert previous[name] == record['before_sha256']
        tree = ast.parse((basis.PROFILE.parent/name).read_bytes())
        tree.body = [node for node in tree.body if getattr(node, 'name', None) not in record['changed_definitions']]
        assert hashlib.sha256(ast.dump(tree, include_attributes=False).encode()).hexdigest() == record['unchanged_ast_sha256']


@pytest.mark.parametrize('defect', ['changed', 'missing'])
def test_every_module_is_required_before_borrowing_prior_source_identity(defect):
    previous = basis._profile()['retained_predecessors'][BASE]['files']
    actual = admission._source_files(basis.PROFILE.parent)
    for name in actual:
        changed = dict(actual)
        if defect == 'missing':
            del changed[name]
        else:
            changed[name] = '0'*64
        assert basis.predecessor_view(changed, previous=previous) is changed
