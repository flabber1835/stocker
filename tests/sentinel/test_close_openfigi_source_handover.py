"""An exact client-only repair preserves economics and complete release history."""
import ast
import hashlib
import inspect
from pathlib import Path

import pytest

from sentinel import economic_manifest as economic
from sentinel import runtime_admission as admission, url_selected_source_basis as basis
from sentinel.feed import openfigi

REVISION = 'a88a403bfe8fb1a5c3dfa13469c84e190e9183f3'
CLOSURE = 'aaa641cb5e9099e817a1d447a94152b4230cc9d4f294950559ecf30e3e50dbd4'
BEFORE = 'dae05c51a10e996850fc724ec44d4d53b5f38b280adf2661910a9bde1014c125'
AFTER = '5700b89e4d83d3d16bd31ff060f7ad5df360a301e49f4cbd0b3812142ce97c79'
INSTALLED_ECONOMICS = '72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6'
WITNESS = Path(__file__).resolve().parents[1]/'support/openfigi-a88a403b.py.txt'


def _classification_unchanged(current):
    prior = WITNESS.read_bytes()
    assert hashlib.sha256(prior).hexdigest() == BEFORE
    trees = [ast.parse(raw) for raw in (prior, current)]
    for tree in trees:
        client = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Client')
        mapping = next(node for node in client.body if getattr(node, 'name', None) == 'mapping')
        client.body.remove(mapping)
    imported = next(node for node in trees[1].body if isinstance(node, ast.ImportFrom)
                    and node.module == 'sentinel.feed.alpaca_transport')
    removed = [item for item in imported.names if item.name in {'_measure', '_request_metrics'}]
    assert len(removed) == 2
    imported.names = [item for item in imported.names if item not in removed]
    assert ast.dump(trees[0], include_attributes=False) == ast.dump(trees[1], include_attributes=False)
    assert economic.local_imports(prior, module_name='sentinel.feed.openfigi') == economic.local_imports(
        current, module_name='sentinel.feed.openfigi')


def test_only_transport_method_and_existing_diagnostic_imports_changed():
    _classification_unchanged(Path(openfigi.__file__).read_bytes())


def test_changed_classification_is_detected_by_independent_witness():
    current = Path(openfigi.__file__).read_bytes()
    original = b"if ALLOWED_TYPES.get(kind) != broad:"
    assert current.count(original) == 1
    with pytest.raises(AssertionError):
        _classification_unchanged(current.replace(original, b'if False:'))


def test_exact_transport_successor_preserves_economics_and_unknown_bytes_do_not(monkeypatch):
    current = Path(openfigi.__file__).read_bytes()
    assert hashlib.sha256(current).hexdigest() == AFTER
    identity = economic.identity(schema='sentinel.test-economic-identity/1')
    assert identity['sha256'] == identity['implementation_sha256'] == INSTALLED_ECONOMICS
    original = economic._module_raw
    monkeypatch.setattr(economic, '_module_raw', lambda name: current+b'\n# unreviewed\n'
        if name == 'sentinel.feed.openfigi' else original(name))
    changed = economic.identity(schema='sentinel.test-economic-identity/1')
    assert changed['sha256'] != identity['sha256']


def test_complete_repair_retains_installed_and_all_prior_release_inventories():
    profile = basis._profile()
    before = profile['retained_predecessors'][REVISION]['files']
    actual = admission._source_files(basis.PROFILE.parent)
    assert len(before) == 540 and admission.source_closure(before) == CLOSURE
    assert basis.RETAINED_PREDECESSORS[REVISION] == (540, CLOSURE)
    assert profile['authority_effect'] == 'NONE'
    assert basis.predecessor_view(actual, previous=before) == before
    delivered = profile['retained_predecessors'][
        'e6a0cfb423c1e1e60afe194d3865c40df98450bc']['files']
    assert admission.source_closure(delivered) == '725e93217854edf9c9a9ffc80da345369305771ccf8993173401fc6dc73d0484'
    assert {name for name in delivered if delivered[name] != before[name]} == {
        'feed/openfigi.py', 'economic_manifest.py', 'url_selected_source_basis.py'}
    for revision, record in profile['retained_predecessors'].items():
        assert (len(record['files']), admission.source_closure(record['files'])) == basis.RETAINED_PREDECESSORS[revision]


def test_successor_hash_guard_omission_is_detected(monkeypatch):
    source = inspect.getsource(economic.identity)
    guard = 'and _sha(raw) == OPENFIGI_TRANSPORT_SUCCESSOR_SHA256'
    assert source.count(guard) == 1
    scope = dict(economic.__dict__)
    scope['_module_raw'] = lambda name: economic._module_raw(name)
    exec(source.replace(guard, 'and True'), scope)
    monkeypatch.setattr(economic, 'identity', scope['identity'])
    with pytest.raises(AssertionError):
        test_exact_transport_successor_preserves_economics_and_unknown_bytes_do_not(monkeypatch)


@pytest.mark.parametrize('name', ['feed/openfigi.py', 'economic_manifest.py',
    'url_selected_source_basis.py', 'runtime_admission.py', 'feed/alpaca_transport.py'])
@pytest.mark.parametrize('defect', ['changed', 'missing'])
def test_partial_or_adjacent_source_cannot_borrow_installed_identity(name, defect):
    before = basis._profile()['retained_predecessors'][REVISION]['files']
    changed = dict(admission._source_files(basis.PROFILE.parent))
    if defect == 'missing':
        del changed[name]
    else:
        changed[name] = '0'*64
    assert basis.predecessor_view(changed, previous=before) is changed
