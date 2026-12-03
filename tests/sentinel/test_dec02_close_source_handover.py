"""Complete close repair edge preserves original financial and historical intent."""
import ast
import hashlib
import json
from pathlib import Path

import pytest

from sentinel import economic_manifest, runtime_admission as admission, url_selected_source_basis as basis
from tests.support.retained_source import INSTALLED, retained_source

BASE = 'ce075e38845c15c9233798bb3977dea996ebad37'
WITNESS = Path(__file__).resolve().parents[1]/'fixtures/dec02-close-source-witness.json'


def test_close_edge_is_complete_and_preserves_every_retained_inventory():
    profile = basis._profile()
    previous = profile['retained_predecessors'][BASE]['files']
    current = admission._source_files(basis.PROFILE.parent)
    actual = profile['retained_predecessors']['53780fbdb64dc6ef0907d9739784105c4d2fa57b']['files']
    assert basis.predecessor_view(current, previous=actual) == actual
    witness = json.loads(WITNESS.read_bytes())
    assert len(previous) == 540 and len(actual) == 542
    assert set(actual)-set(previous) == set(witness['added'])
    assert {name for name in actual if actual[name] != previous.get(name)} == {
        *witness['added'], *witness['modules'], 'url_selected_source_basis.py'}
    assert witness['source_sha256'] == admission.source_closure(previous) == (
        '08743a49eb0a989c25899d98e9e2d57f88f3c3bd68e64be805536cd1361febf5')
    # Only the complete current candidate is authenticated by the current checker.
    assert basis.predecessor_view(current, previous=previous) == previous
    assert basis.predecessor_view(actual, previous=previous) is actual
    for revision, record in profile['retained_predecessors'].items():
        assert (len(record['files']),admission.source_closure(record['files'])) == basis.RETAINED_PREDECESSORS[revision]
    assert economic_manifest.identity(schema='sentinel.close-repair-economic-proof/1')['sha256'] == (
        '72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6')


def test_only_documented_operational_definitions_and_constants_changed():
    witness = json.loads(WITNESS.read_bytes())
    previous = basis._profile()['retained_predecessors'][BASE]['files']
    for path, record in witness['modules'].items():
        assert previous[path] == record['before_sha256']
        tree = ast.parse(retained_source(INSTALLED, path))
        tree.body = [node for node in tree.body if getattr(node,'name',None) not in record['changed_definitions']
            and not (isinstance(node,ast.Assign) and any(isinstance(target,ast.Name)
                and target.id in record['changed_constants'] for target in node.targets))]
        assert hashlib.sha256(ast.dump(tree,include_attributes=False).encode()).hexdigest() == record['unchanged_ast_sha256']


@pytest.mark.parametrize('name', ['panel/revision_commit.py','shadow_health_renewal.py', 'panel/review.py',
    'panel/readiness_handoff.py','rolling_runtime.py','shadow_supervisor.py','operational_schema.py'])
@pytest.mark.parametrize('defect',['missing','changed'])
def test_incomplete_or_changed_repair_never_borrows_predecessor_authority(name, defect):
    previous = basis._profile()['retained_predecessors'][BASE]['files']
    changed = dict(admission._source_files(basis.PROFILE.parent))
    if defect == 'missing':
        del changed[name]
    else:
        changed[name] = '0'*64
    assert basis.predecessor_view(changed, previous=previous) is changed
