"""Exact test-only predecessor reconstruction for the Alpaca coverage changes."""
import hashlib
import json
from pathlib import Path
from functools import lru_cache


BASE_REVISION = '2adeda3b18e9323827e9d12e8782034c3ecc3e55'
BASE_STRATEGY = '421a1697353ced9bdb0efba82150e900265c8f1bb7e296dbb7f6423b40a6cc81'
BASE_DATA_SEMANTICS = '4e0527eb06780b744fefeadc47e2b18c2cdaacfa77ffa24946a569c5e59b0b1b'
CURRENT_STRATEGY = 'dd92db0ef465e62b3d8e18d1b70d562a611c3c4efe67528f48a87ad143ccc13e'
CURRENT_DATA_SEMANTICS = 'c9ea97a11425abc316466f6397fe03cdd881a2c2c979d8ba7eefeb751185bcb9'
ROOT_CAUSE_BASE_REVISION = '1b4bcbfc7587927b7dd8a098315a65802dd7691e'
ROOT_CAUSE_CHANGED_COMPILERS = frozenset({
    'sentinel.core.kernel', 'sentinel.core.session',
    'sentinel.core.window_continuity', 'sentinel.core.window_material',
    'sentinel.feed.alpaca_observation', 'sentinel.feed.operational_snapshot',
    'sentinel.feed.rolling_builder',
})
_ROOT_CAUSE_FIXTURE = Path(__file__).with_name('root-cause-1b4bcbc-economic-successor.json')
_ROOT_CAUSE_FIXTURE_SHA = '169254eee95ed024ba70d3d6d5e5485aa1abbc20fff10dd273fb0cb5692428bb'
CHANGED_COMPILERS = frozenset({
    'sentinel.core.window_continuity', 'sentinel.execution.reconcile',
    'sentinel.feed.operational_snapshot',
})
_FIXTURE = Path(__file__).with_name('alpaca-coverage-2adeda3-compilers.json')
_FIXTURE_SHA = '6b5a5f4849de1d08b66d4151b9ea9165be59f98aa4fc9e28a811b617c9e63271'
PAPER_OWNERS = frozenset({'cash', 'execution', 'targets'})
_PAPER_FIXTURE = Path(__file__).with_name('alpaca-coverage-2adeda3-paper.json')
_PAPER_FIXTURE_SHA = 'c76f5cee6d30e2e37cc40159afa5c84a074aa646b363dd2fd5f4505a2da622c2'


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


@lru_cache(maxsize=1)
def _root_cause_fixture():
    raw = _ROOT_CAUSE_FIXTURE.read_bytes()
    assert _sha(raw) == _ROOT_CAUSE_FIXTURE_SHA
    value = json.loads(raw)
    assert value['schema'] == 'sentinel.root-cause-economic-successor/1'
    assert value['base_revision'] == ROOT_CAUSE_BASE_REVISION
    assert set(value['files']) == ROOT_CAUSE_CHANGED_COMPILERS
    return value['files']


def prior_root_cause(module, raw):
    """Select the exact pre-PR economic source without changing older fixtures."""
    if module not in ROOT_CAUSE_CHANGED_COMPILERS:
        return raw
    record = _root_cause_fixture()[module]
    if _sha(raw) == record['before_sha256']:
        return raw
    assert _sha(raw) == record['after_sha256'], 'unreviewed root-cause economic source'
    for edit in reversed(record['edits']):
        before, after = edit['before'].encode(), edit['after'].encode()
        assert before != after and raw.count(after) == 1
        raw = raw.replace(after, before, 1)
    assert _sha(raw) == record['before_sha256'], 'root-cause predecessor differs'
    return raw


def prior_root_cause_reader(read):
    return lambda name: prior_root_cause(name, read(name))


def predecessor(module, raw):
    """Undo only the exact successor to recover independently pinned Git bytes."""
    raw = _before_sealed_read(module, raw)
    return _reverse(module, raw, path=_FIXTURE, fixture_sha=_FIXTURE_SHA,
                    kind='compiler', members=CHANGED_COMPILERS)


def _before_sealed_read(module, raw):
    if module == 'sentinel.feed.operational_snapshot' and b'checkpoint_lineage_access.has_lineage(conn)' in raw:
        assert _sha(raw) == '67deeca19f7a0c1bede2698bcfc4312b26d0ce6edfa0a645f84381bdc241df2f'
        raw = raw.replace(b'from sentinel import checkpoint_lineage_access, rolling_checkpoint\n',
                          b'from sentinel import rolling_checkpoint\n', 1).replace(
            b'not checkpoint_lineage_access.has_lineage(conn):\n', b'not rolling_checkpoint.lineage_names(conn):\n', 1)
    pins = {
        'sentinel.feed.operational_snapshot': ('a2006149cd4448ce456f39e499720564e08ac2c9c6e38d783bf12f99a9d638dc',
            '758282bc0bab1bc0692283fda7b6069c51a0eb2affb614be650396927ac26ca9'),
        'sentinel.feed.rolling_store': ('62eba292f30e06efdc58a9e9745c4bbbeaa3b490c3dae9718293947ed089de89',
            '7dca4426c630fd0f8c124e3b1dc9d1457e0d96780e56e04888a45f70fdc0ccc1'),
    }
    if module in pins and b'@broker_read_material.sealed\n' in raw:
        assert _sha(raw) == pins[module][0], 'unreviewed sealed source reader'
        raw = raw.replace(b'from sentinel.feed import broker_read_material, ', b'from sentinel.feed import ', 1)
        raw = raw.replace(b'@broker_read_material.sealed\n', b'', 1)
        assert _sha(raw) == pins[module][1], 'sealed source predecessor differs'
    return raw


def paper_predecessor(module, raw):
    return _reverse(module, raw, path=_PAPER_FIXTURE, fixture_sha=_PAPER_FIXTURE_SHA,
                    kind='paper', members=PAPER_OWNERS)


def _reverse(module, raw, *, path, fixture_sha, kind, members):
    fixture = path.read_bytes()
    assert _sha(fixture) == fixture_sha
    value = json.loads(fixture)
    assert value['schema'] == f'sentinel.alpaca-coverage-{kind}-fixture/1'
    assert value['base_revision'] == BASE_REVISION
    assert set(value['files']) == members
    record = value['files'][module]
    assert _sha(raw) == record['after_sha256'], 'source is not the reviewed Alpaca successor'
    for pair in record['edits']:
        before, after = pair['before'].encode(), pair['after'].encode()
        assert before and after and before != after and raw.count(after) == 1
        raw = raw.replace(after, before, 1)
    assert _sha(raw) == record['before_sha256'], 'Git predecessor did not reconstruct exactly'
    return raw


def predecessor_reader(read):
    """Keep historical architecture checks on their original exact compiler set."""
    historical = prior_root_cause_reader(read)
    previous = {name: predecessor(name, historical(name)) for name in CHANGED_COMPILERS}
    return lambda name: previous[name] if name in previous else _before_sealed_read(name, historical(name))
