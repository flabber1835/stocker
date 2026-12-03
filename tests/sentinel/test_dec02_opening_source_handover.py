"""Only the documented operational methods can inherit the installed identity."""
import ast
import hashlib
import json
from pathlib import Path

import pytest

from sentinel import economic_manifest, runtime_admission as admission, url_selected_source_basis as basis
from tests.support.retained_source import DEC02_OPENING, retained_source

REVISION = 'd552697bac80b7ffd43bf22116ba3e0a52cd84af'
CLOSURE = 'c6469d7b2c910f2719dca2075f3b8eb2cd4d4a20088604f5304189512764407f'
WITNESS = Path(__file__).resolve().parents[1]/'fixtures/dec02-operational-source-witness.json'


def opening_endpoint():
    actual = admission._source_files(basis.PROFILE.parent)
    endpoint = basis._profile()['retained_predecessors']['ce075e38845c15c9233798bb3977dea996ebad37']['files']
    assert basis.predecessor_view(actual, previous=endpoint) == endpoint
    return endpoint


def test_exact_operational_edge_preserves_every_predecessor_and_economics():
    profile = basis._profile()
    previous = profile['retained_predecessors'][REVISION]['files']
    actual = opening_endpoint()
    witness = json.loads(WITNESS.read_bytes())
    assert witness['revision'] == REVISION and witness['source_sha256'] == CLOSURE
    assert len(previous) == len(actual) == 540 and admission.source_closure(previous) == CLOSURE
    assert {name for name in actual if actual[name] != previous[name]} == {
        *witness['modules'], 'url_selected_source_basis.py'}
    assert profile['authority_effect'] == 'NONE'
    assert basis.predecessor_view(admission._source_files(basis.PROFILE.parent), previous=previous) == previous
    for revision, record in profile['retained_predecessors'].items():
        assert (len(record['files']), admission.source_closure(record['files'])) == basis.RETAINED_PREDECESSORS[revision]
    identity = economic_manifest.identity(schema='sentinel.test-economic-identity/1')
    assert identity['sha256'] == identity['implementation_sha256'] == '72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6'


def test_only_documented_definitions_changed_from_independent_base_ast():
    witness = json.loads(WITNESS.read_bytes())
    previous = basis._profile()['retained_predecessors'][REVISION]['files']
    for path, record in witness['modules'].items():
        assert previous[path] == record['before_sha256']
        tree = ast.parse(retained_source(DEC02_OPENING, path))
        tree.body = [node for node in tree.body if getattr(node,'name',None) not in record['changed_definitions']]
        if path == 'execution/account_status.py':
            tree.body = [node for node in tree.body if not (
                isinstance(node,ast.Import) and [(item.name,item.asname) for item in node.names] == [('json',None)])]
        assert hashlib.sha256(ast.dump(tree,include_attributes=False).encode()).hexdigest() == record['unchanged_ast_sha256']


def test_close_audit_retains_the_exact_published_candidate():
    profile = basis._profile()
    published = profile['retained_predecessors']['c1c971daf1854dd9c065ad0d267c6bdea5993167']['files']
    actual = opening_endpoint()
    assert len(published) == 540
    assert admission.source_closure(published) == 'f0d011dfe8a8180858f5cda9e0b6c25fcc65e8ecb28011d441a3e1bc160de941'
    assert {name for name in actual if actual[name] != published[name]} == {
        'panel/composition.py','panel/delivery.py','panel/operational_snapshot.py','url_selected_source_basis.py'}
    assert basis.predecessor_view(admission._source_files(basis.PROFILE.parent),previous=published) == published


@pytest.mark.parametrize('name', ['execution/account_status.py','execution/opening_display.py',
    'panel/composition.py','panel/delivery.py','panel/presentation.py','panel/projection_service.py',
    'url_selected_source_basis.py','runtime_admission.py','economic_manifest.py'])
@pytest.mark.parametrize('defect', ['missing','changed'])
def test_partial_or_changed_operational_source_cannot_borrow_prior_identity(name, defect):
    previous = basis._profile()['retained_predecessors'][REVISION]['files']
    actual = admission._source_files(basis.PROFILE.parent)
    changed = dict(actual)
    if defect == 'missing':
        del changed[name]
    else:
        changed[name] = '0'*64
    assert basis.predecessor_view(changed,previous=previous) is changed
