"""Compact storage preserves independently pinned complete original inventories."""
from copy import deepcopy
import hashlib
import inspect
import json

import pytest

from scripts.sentinel_source_history import encoded, pool_history
from sentinel import runtime_admission as admission, url_selected_source_basis as basis
from tests.support.source_history import expanded_profile, stored_deltas


def test_original_twenty_two_maps_keep_the_independently_recorded_git_witness():
    profile = basis._profile()
    original_revisions = {
        '29ff5f6592a46e89f13ed5d8416503071dc74ccf',
        '2e5e856c34e50958810a51f89e32b20db6a776a2',
        '34a28504a87610fd5c159115fc0b75017ae944ea',
        '35e3a118a8ee4d4efea5857f6e96d4dd8e23724a',
        '403617ec3df4ba0950a989fa140038802f7e7b6e',
        '4122aa29bc86dcf5c4e5d6a91047030a95bf9890',
        '4a08f5961a2dd0d5b174509b6afa4aa7d61d88a3',
        '4a395bfb4f13ba0f34fa0121fa62991fe7b38fed',
        '4bca82da1daff430b4f087493e4f200d2e9719dd',
        '64da9cccb49040acc4f32434bcdf6c31b7b6259e',
        '67458b20746979d08b8091f4519122bca528174f',
        '71b7c2a113dca8882f4cbf7a03d79f771e383092',
        '8fafcfae9c46f471a834d7bd221497d6d940732a',
        'a0a82c6ad9211fdcf9fdad9faa801b8af65239ea',
        'b0d516022b1cc20375d987e7cf94236ce061710f',
        'ba05fe76950fe6d976e08edaadfd88a9e39dec0e',
        'bdb975c88c90a80c1ee7c98aed6dceeee12c8fc5',
        'c0d4ed7b6888e63c9d49584c6fcf063c6950f8f9',
        'c2569a4cb5085db15e24222478a1d5c98c53c74f',
        'e97a15753a71cb7e4e033db6171f1a2ee0e15955',
        'f58c22fba3d3f88d410084d051ca86b7d99562df',
        'fcfbd7b1e8bd1134ad14563347ab9df0980c545f',
    }
    original = {revision: profile['retained_predecessors'][revision] for revision in original_revisions}
    # Canonical aggregate of every complete map in Git 430462d95, independently
    # captured before conversion; no historical digest was re-pinned.
    assert len(original) == 22
    raw = json.dumps(original, sort_keys=True, separators=(',', ':')).encode()
    assert hashlib.sha256(raw).hexdigest() == 'e4d001f0bee019132a70eb069d002472b6a451b1921637e99d185ce56c8246a5'
    prior = profile['retained_predecessors'][basis.STARTUP_PROFILE_PREDECESSOR_REVISION]['files']
    assert len(prior) == 463
    assert admission.source_closure(prior) == 'fbacab07df6d2cc5410ad2e3ec3825b7e50a576ab2be0382e8dc37da123e8a5a'
    actual = profile['retained_predecessors'][basis.ACTIVATION_HEALTH_PREDECESSOR_REVISION]['files']
    assert set(actual) == set(prior)
    assert {name for name in prior if actual[name] != prior[name]} == {
        'panel/projection_worker.py', 'panel/projection_service.py',
        'panel/presentation.py', 'url_selected_source_basis.py'}
    assert basis.predecessor_view(admission._source_files(basis.PROFILE.parent), previous=prior) == prior


def test_storage_is_small_and_roundtrip_preserves_every_logical_map():
    raw = basis.PROFILE.read_bytes()
    logical = expanded_profile()
    # The number of retained releases can grow. Compare compact storage with
    # the same complete maps, while keeping the loader's absolute size bound.
    compact_bytes = len(raw)
    expanded_bytes = len(json.dumps(logical, sort_keys=True, separators=(',', ':')).encode())
    assert compact_bytes < 1_000_000
    assert compact_bytes * 4 < expanded_bytes
    assert encoded(logical) == raw
    assert logical == basis._profile()
    assert set(logical['retained_predecessors']) == set(basis.RETAINED_PREDECESSORS)


def test_shared_paths_are_validated_once_and_every_complete_map_is_still_hashed(monkeypatch):
    wire = stored_deltas()
    maps, closures = [], []
    original_map, original_closure = basis._source_map, basis._validated_closure
    def validated(value):
        maps.append(len(value))
        return original_map(value)
    def hashed(value):
        closures.append(len(value))
        return original_closure(value)
    monkeypatch.setattr(basis, '_source_map', validated)
    monkeypatch.setattr(basis, '_validated_closure', hashed)
    profile = basis._profile()
    assert maps == [len(wire['base_files']), len(wire['candidate_files']), len(wire['retained_anchor_files']),
                    *(len(record['overrides']) for record in wire['retained_predecessors'].values())]
    assert len(closures) == 2+len(profile['retained_predecessors'])


def repin_wire(tmp_path, monkeypatch, value):
    raw = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    target = tmp_path/'changed-profile.json'
    target.write_bytes(raw)
    monkeypatch.setattr(basis, 'PROFILE', target)
    monkeypatch.setattr(basis, 'PROFILE_SHA256', hashlib.sha256(raw).hexdigest())


@pytest.mark.parametrize('fault', ['redundant', 'conflict', 'duplicate', 'unsorted',
    'unknown_removal', 'bad_path', 'bad_digest', 'recursive', 'files', 'foreign_field', 'missing_map'])
def test_repinning_compact_wire_cannot_admit_ambiguous_or_foreign_maps(tmp_path, monkeypatch, fault):
    value = stored_deltas()
    revision = basis.RETAINED_REVISION
    record = value['retained_predecessors'][revision]
    candidate = value['retained_anchor_files']
    if fault == 'redundant':
        name = next(name for name in candidate if name not in record['overrides'] and name not in record['removed'])
        record['overrides'][name] = candidate[name]
    elif fault == 'conflict':
        name = next(name for name in record['overrides'] if name in candidate)
        record['removed'] = sorted([*record['removed'], name])
    elif fault == 'duplicate':
        record['removed'].append(record['removed'][0])
    elif fault == 'unsorted':
        record['removed'].reverse()
    elif fault == 'unknown_removal':
        record['removed'] = sorted([*record['removed'], 'unknown.py'])
    elif fault == 'bad_path':
        record['overrides']['../unknown.py'] = 'f'*64
    elif fault == 'bad_digest':
        record['overrides']['foreign.py'] = 'not-a-digest'
    elif fault == 'recursive':
        record['parent'] = revision
    elif fault == 'files':
        record['files'] = {}
    elif fault == 'missing_map':
        del value['retained_predecessors'][revision]
    else:
        record['foreign'] = True
    repin_wire(tmp_path, monkeypatch, pool_history(value))
    with pytest.raises(ValueError, match='URL_SOURCE_'):
        basis._profile()


def test_redundant_delta_guard_has_an_executed_falsifier(tmp_path, monkeypatch):
    source = inspect.getsource(basis._expand_retained)
    guard = 'any(anchor.get(name) == digest for name, digest in overrides.items())'
    assert source.count(guard) == 1
    namespace = {}
    exec(compile(source.replace(guard, 'False'), 'removed-canonical-delta-guard', 'exec'),
         basis.__dict__, namespace)
    monkeypatch.setattr(basis, '_expand_retained', namespace['_expand_retained'])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_repinning_compact_wire_cannot_admit_ambiguous_or_foreign_maps(tmp_path, monkeypatch, 'redundant')


def test_complete_map_count_remains_independently_pinned(tmp_path, monkeypatch):
    value = deepcopy(expanded_profile())
    revision = basis.STARTUP_PROFILE_PREDECESSOR_REVISION
    del value['retained_predecessors'][revision]['files']['panel/projection_worker.py']
    record = value['retained_predecessors'][revision]
    record['source_sha256'] = basis._closure(record['files'])
    repin_wire(tmp_path, monkeypatch, json.loads(encoded(value)))
    with pytest.raises(ValueError, match='RETAINED_PREDECESSOR_CHANGED'):
        basis._profile()


def test_source_map_count_has_a_finite_bound():
    with pytest.raises(ValueError,match='SOURCE_MAP_CHANGED'):
        basis._source_map({f'module{n}.py':'a'*64 for n in range(1025)})


def test_candidate_edits_do_not_rewrite_historical_deltas():
    logical = expanded_profile()
    before = json.loads(encoded(logical))['retained_predecessors']
    logical['candidate_files'] = {name: 'f'*64 for name in logical['candidate_files']}
    logical['candidate_files']['new_candidate_only.py'] = 'e'*64
    assert json.loads(encoded(logical))['retained_predecessors'] == before


def test_candidate_anchor_regression_has_an_executed_falsifier(monkeypatch):
    from scripts import sentinel_source_history as serializer
    source = inspect.getsource(serializer.compact)
    guard = "value.get('retained_anchor_files', value['candidate_files'])"
    assert source.count(guard) == 1
    namespace = {}
    exec(compile(source.replace(guard, "value['candidate_files']"),
         'moving-anchor-falsifier', 'exec'), vars(serializer), namespace)
    monkeypatch.setattr(serializer, 'compact', namespace['compact'])
    with pytest.raises(AssertionError):
        test_candidate_edits_do_not_rewrite_historical_deltas()


def test_repinning_profile_cannot_change_the_fixed_anchor(tmp_path, monkeypatch):
    logical = expanded_profile()
    logical['retained_anchor_files']['execution/commands.py'] = 'f'*64
    # Re-encode all deltas so the complete historical maps stay unchanged.
    # Only the independent anchor pin can reject this redundant rebasing.
    repin_wire(tmp_path, monkeypatch, json.loads(encoded(logical)))
    with pytest.raises(ValueError, match='RETAINED_ANCHOR_CHANGED'):
        basis._profile()


def test_fixed_anchor_guard_has_an_executed_falsifier(tmp_path, monkeypatch):
    source = inspect.getsource(basis._profile)
    guard = '(len(anchor), _validated_closure(anchor)) != RETAINED_PREDECESSORS[FRACTIONAL_PREDECESSOR_REVISION]'
    assert source.count(guard) == 1
    namespace = {}
    exec(compile(source.replace(guard, 'False'), 'fixed-anchor-falsifier', 'exec'),
         vars(basis), namespace)
    monkeypatch.setattr(basis, '_profile', namespace['_profile'])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_repinning_profile_cannot_change_the_fixed_anchor(tmp_path, monkeypatch)

@pytest.mark.parametrize(('revision', 'count', 'digest'), [
    ('ba017fc71bcf2e7da48a46790d30579a84cb0f1c', 537,
     '3f0c03c819637bd171d1693f01a1fd5cad9b27257dd9b2e250ec981ccad4e64f'),
    ('1b4bcbfc7587927b7dd8a098315a65802dd7691e', 536,
     '75cf6c9ee8cdc7d42f6d3e5f22fb0f39de8ffb5e9c2494ed63d79e3fdec0c427'),
    ('4e4c82b8caf4acb531c9c3777b1c1998201175ed', 536,
     '8ff4f5d959c14fa81d57e9a04c52c0d1f14e2d6e6f64e6a4c78c751a13c1d0dd'),
    ('d0a9bb5f1c5ce4321c4ffb5ea838061239ad925d', 492,
     'ecd02b17d48e59ecb5d8a28096a1a8d696b10735c0d614a0956feff371b1fbd2'),
    ('3603de84ef193e0e07f6fe6adfbde410418af204', 497,
     '1950aaf9b930185c9afe595483cb2dc32a777fda67d48626a17e589fca41c30e'),
    ('4ce1dc299dd781fb223f5b8b59c3beff0fcddf95', 499,
     'e9f2380588311f59d6ec70b9c27da79fafe17f79852959ae34c5ede247195551'),
    ('2a185a434347451c33f6649105f1feba8c06290c', 499,
     '19d2612d82201c668fcf338f7c13c06287760eba8798cce5f2dc881105f24fab'),
    ('2adefdf5b625d3969a71255dd89a849157fd6b76', 500,
     '766258819c70f7cc43b4cd0e7dff8e466933460d3010cd2e8b14bd2a4fb3c86c'),
    ('d76e8281671fe26319aec839a603cf89341baac0', 500,
     'd853b854c38ce7aba19eafef3fa3f486ab252798b219afb253c004707ae4e969'),
    ('0f26fdb21123ae8677b933bcbc71250715cfcff5', 500,
     '522fc3adfb1889179c7ffa6a0341a909ec3adb34a6d898a6264e743b797ce7a4'),
    ('5a5331d435705f23d2b6d6228a6ec8fda8c94979', 500,
     '1d0a33e3a6b3d31b754f5f72a12657cca7f04a84ed1bad4131dda1326001fa06'),
], ids=['installed-pr653', 'installed-main-20261128', 'installed-pr650', 'installed-pr605',
        'installed-pr606', 'installed-nov18-posttrade', 'installed-pr607',
        'installed-pr608', 'installed-pr610', 'installed-pr611',
        'installed-pr612'])
def test_opening_fixes_retain_exact_installed_source(revision, count, digest):
    predecessor = basis._profile()['retained_predecessors'][revision]['files']
    assert len(predecessor) == count
    assert admission.source_closure(predecessor) == digest
    actual = admission._source_files(basis.PROFILE.parent)
    assert basis.predecessor_view(actual, previous=predecessor) == predecessor
    altered = {**actual, 'automation/env_config.py': 'f' * 64}
    assert basis.predecessor_view(altered, previous=predecessor) == altered


@pytest.mark.parametrize('fault', ['duplicate', 'unused', 'negative', 'bool', 'out-of-range'])
def test_pooled_object_identity_is_canonical_even_after_repin(tmp_path, monkeypatch, fault):
    value = json.loads(basis.PROFILE.read_bytes())
    pool = value['retained_objects']
    record = next(item for item in value['retained_predecessors'].values() if item['overrides'])
    if fault == 'duplicate':
        pool.insert(0, pool[0])
    elif fault == 'unused':
        pool.append(['zzzzz.py', '0'*64])
    else:
        record['overrides'][0] = {'negative': -1, 'bool': False, 'out-of-range': len(pool)}[fault]
    repin_wire(tmp_path, monkeypatch, value)
    with pytest.raises(ValueError, match='RETAINED_POOL_CHANGED'):
        basis._profile()
