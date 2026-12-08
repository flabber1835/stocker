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

# Exact reviewed parity-repair successor spans; archived prior hashes stay fixed.
_PARITY_REPAIR_PREDECESSOR = 'f84353d3d8330ead7e1242dc3166749523093799'
_PARITY_REPAIR_EDITS = {
    'sentinel.core.kernel': (
        '5e8473d7dd9db3ae15e98ce2b70c2aca6b8f5333c54bf1ad333d5bd82d8740b1',
        (
            (1786, 1817, '7a65be9ece0d59ded6ad8a5f56e8326ffeace727b15891270cd3d508d1b11d20', b''),
            (2095, 2165, '5d268d2f843b007d5d0296ced5cae32a8f35e3ab9aad9de22277106e1651796f', b'                           running_identity):\n'),
            (2393, 2511, '28a14341cb94c590ea6b6835c006613e4cdd34e73e2f3fa3449628cdfe3829fb', b'    if window_policy.enabled(running_identity):\n'),
            (6310, 6490, '8301a543da94c8df5f65904d8cd68e85dfc1589406b8794ffaaa49003423312b', b''),
            (8181, 8237, 'd721b67ec943b8c1cf375fe42d6b9238c3000b496d3cf99708200b322a7a0312', b''),
            (8285, 8397, '4459de9212df5ecd2a314b077261302a4f37b94ce274533839039917381e3655', b'        from sentinel.core.window_material import install\n'),
            (8508, 8996, 'fef0d4ae9fcdb5e7a10fed21f374215499086b1eaa4fe78332f682050066faf1', b''),
            (19755, 19874, '0865822252ed2ae3e4e6c5b4a7e7f225ea6a1a61950d9e4b51c760ecf5aaf3a5', b'        feed, last_known, wealth_core, pending_state, median5_state, running_identity)\n'),
            (20701, 20756, '057b5388c7c5bfc1fc8df4d0ac5c7e5dac0fe232799de2984604b89603154443', b''),
        ),
    ),
    'sentinel.core.session': (
        '01de123e67cbd08560e4a8151cca1f8e1db0a428c6476ee01bff3e59e89c6158',
        (
            (1557, 1624, '4dd2985c63b3f20cff3f7c257b373398574e27de25ed69da6a8c431f33fa2fbb', b''),
            (7657, 8761, '1eb306acdf4e3fd3c49d6edcfb739279192c6ae049b1b0e47a5df239d331578a', b''),
            (17850, 17896, '005b444385d774dfbbf1daac0fd4ed5cd181d67e6e32abacb385a5f212cb07e7', b''),
            (23693, 23972, '11e46585912fe425274fcfb567f5413b2152a18766ab1fe42d4528cded8f4180', b'        protected = _path_dependent_security_ids(\n            raw["wealth_core"], raw["pending"])\n'),
            (24369, 24443, '9f91aec323090422296a88951e1d52a150955bf0f3aad1e88f6a1421725ae406', b'        raw["last_known"] = _bounded_last_known(raw["last_known"], protected)\n'),
            (25245, 25606, '9db80eead978c12f66720e2a9b9abacbcef3b67adbbdea22a4e5a95873e0363c', b''),
            (26334, 26592, '0ec9b65a8d1ea3548692f33e1efab48c4cc78564dff005e97fd5a66edfacdb30', b'        protected = _path_dependent_security_ids(\n            migrated.get("wealth_core") or {}, migrated.get("pending") or [])\n'),
            (26769, 26822, 'ab89616b0253253448dc525f6f177b6151a66a2ec4e887541edc71a27090f1fa', b'            migrated.get("last_known") or {}, protected)\n'),
        ),
    ),
    'sentinel.core.window_material': (
        '9558ee02e29c783a86b98a01be0f3bbc4562a1f2c896d7a4a0a50143c7af15ca',
        (
            (603, 821, 'a3c2911f1fcf66c41c1c34072ce3ec3fedccdc7665530863b8c206e67ccc33f6', b'from sentinel.core.session import _price_dependent_security_ids\n'),
            (1849, 2028, 'a3d7c35ee3c2bee6730b0ac42a7eab936636813f492ee62d03e0439755bba457', b"    schema_id: Literal['sentinel.current-window-features/1'] = Field(\n        default='sentinel.current-window-features/1', alias='schema')\n"),
            (2390, 2771, 'f4a9db6a235466c3012c9f87b9083f6a1c308c2b3f8b774add2c1929447b6002', b'def protected(prior):\n    ids = _price_dependent_security_ids(prior.wealth_core, prior.pending)\n'),
            (6433, 6496, 'd0efc23ce0e10b78ba28347ec051ce5957a8be8a48ebec71e5de5aa26967cc54', b'    live = protected(prior)\n'),
        ),
    ),
}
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


def _prior_parity_repair(module, raw, record):
    """Recover the sealed pre-repair source before the older fixture reversal."""
    if module not in _PARITY_REPAIR_EDITS or _sha(raw) == record['after_sha256']:
        return raw
    current_sha, edits = _PARITY_REPAIR_EDITS[module]
    assert _sha(raw) == current_sha, 'unreviewed activation parity successor'
    from sentinel import url_selected_source_basis as basis
    profile = basis._profile()
    path = module.removeprefix('sentinel.').replace('.', '/') + '.py'
    assert profile['candidate_files'].get(path) == current_sha
    assert (profile['retained_predecessors'][_PARITY_REPAIR_PREDECESSOR]
            ['files'].get(path) == record['after_sha256'])
    for start, end, successor_sha, predecessor in reversed(edits):
        assert _sha(raw[start:end]) == successor_sha
        raw = raw[:start] + predecessor + raw[end:]
    assert _sha(raw) == record['after_sha256'], 'parity repair predecessor differs'
    return raw


def prior_parity_repair(module, raw):
    """Recover the authenticated pre-repair source for historical witnesses."""
    assert module in _PARITY_REPAIR_EDITS
    return _prior_parity_repair(module, raw, _root_cause_fixture()[module])


def before_compact_prices(module, raw):
    """Reconstruct only the two exact installed files used by historical proofs."""
    name = module.removeprefix('sentinel.feed.')
    if name not in ('rolling_builder', 'acquisition_parts'):
        return raw
    fixture = Path(__file__).with_name('pre-compact-price-readers.json').read_bytes()
    assert _sha(fixture) == 'c832ed7041543d2742c18eee0a340d8e936ce1aaf3127bf45bcdbf1d1e02a1e0'
    change = json.loads(fixture)['files'][name]
    if _sha(raw) != change['after']:
        return raw
    lines = raw.splitlines(keepends=True)
    for start, end, old in reversed(change['reverse']):
        lines[start:end] = [old.encode()]
    prior = b''.join(lines)
    assert _sha(prior) == change['before']
    return prior


def historical_price_storage(monkeypatch):
    from sentinel.feed import acquisition_parts
    target = Path(acquisition_parts.__file__).resolve()
    read = Path.read_bytes
    prior = before_compact_prices('sentinel.feed.acquisition_parts', read(target))
    assert _sha(prior) == '77cfd5200689d7e554b4c4fc14fda37a8a9a9236fa7692d0c5d014f78e006862'
    monkeypatch.setattr(Path, 'read_bytes', lambda path: prior if path == target else read(path))


def prior_root_cause(module, raw):
    """Select the exact pre-PR economic source without changing older fixtures."""
    if module not in ROOT_CAUSE_CHANGED_COMPILERS:
        return raw
    raw = before_compact_prices(module, raw)
    if (module == 'sentinel.feed.alpaca_observation' and
            _sha(raw) == 'b9986bb222f49b01a3b18b87442c717ab3d0e6dbb50b5c30530a962d60aa5ab7'):
        legacy = Path(__file__).with_name('legacy_alpaca_pairing.py').read_bytes()
        start = raw.index(b'def _validated_bars(')
        end = raw.index(b'def _adjustment_interval(', start)
        raw = raw[:start] + legacy[legacy.index(b'def bar_page_rows('):] + b'\n\n' + raw[end:]
        assert _sha(raw) == 'a8d41f5f104ea864f7a090d6d9b20fb713de377e7ab9183150c70cf31e4fd978'
    record = _root_cause_fixture()[module]
    if _sha(raw) == record['before_sha256']:
        return raw
    raw = _prior_parity_repair(module, raw, record)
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
    if module == 'sentinel.execution.reconcile':
        raw = before_opening_refusal(raw)
    raw = _before_sealed_read(module, raw)
    return _reverse(module, raw, path=_FIXTURE, fixture_sha=_FIXTURE_SHA,
                    kind='compiler', members=CHANGED_COMPILERS)


def before_opening_refusal(raw):
    if _sha(raw) != '8359fdcd6195eb59b5bf57c9ce44f6a76522b9c69383b9a38dab64fcbd8783b2':
        return raw
    changed = (b'            confirmed = fill_integrity.retain_reconciliation_refusal('
               b'conn, observation, exc, exact_evidence, fill_orders)\n'
               b'            native_fill_integrity_refused = native_fill_integrity_refused or confirmed\n')
    assert raw.count(changed) == 1
    previous = raw.replace(changed, b'            fill_integrity.retain_refusal(conn, observation, exc)\n')
    assert _sha(previous) == '7fbb5db6585ec8a1e9c8690d7472188d1578fbc39b4d477b8f7394e0a7ce2de5'
    return previous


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
