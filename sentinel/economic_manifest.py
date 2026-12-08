"""Economic implementation identity, independent of the full runtime attestation.

The one initial extraction witness retains the predecessor's behavioral book
identity only for its complete exact economic implementation. Subsequent
operational releases retain their actual runtime hashes. Changed economic
bytes acquire their actual new implementation identity; unknown dependency
edges refuse rather than falling outside the manifest silently.
"""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import re
from functools import lru_cache

MANIFEST_SHA256 = 'b20eff9899dd956ddf26f70cfb899cccab29c625f0f49c84fdee3c42970c61b3'
MANIFEST = Path(__file__).with_name('economic-implementation-v2.json')
PREDECESSOR = 'b2e308bb664718da373175f1a7d988d07b159ae2'
PREDECESSOR_DATA_SEMANTICS_SHA256 = '38c750bd9bb244bc71600aaeba8c4aad22d2095747f4199e9ac4e0bd433425cb'
RETIREMENT_SHA256 = '9dcf894f8a4b3026b3403e9357317afd1032088116b667ee0356a66f50189ba2'
OPENFIGI_TRANSPORT_SUCCESSOR_SHA256 = '5700b89e4d83d3d16bd31ff060f7ad5df360a301e49f4cbd0b3812142ce97c79'
COMPACT_WINDOW_MODULE = 'sentinel.core.window_material'
COMPACT_WINDOW_SHA256 = 'ce7ef77041f9b4fd5f8517254a6e39053a202ef34740535e4570fddd65e57435'
SNAPSHOT_ADMISSION_SHA256 = '8b7cba0d389fa93aa597c4cf95923b359ae414c01cf91e1457cd656e6329bc2a'
SNAPSHOT_RECOVERY_SHA256 = '2adb723c2dd51972540bb0f0009ff2fc8da3b6ffafc3621003d6f231ed50a4f1'
SNAPSHOT_RETIRED_EDGE_SHA256 = '9c05134de105a65f1e68e3f2c81bff5d244e3dc2c73c39dc0c9cec1c1d6d4ff1'
SNAPSHOT_RECOVERY_PREDECESSOR_SHA256 = '25540d4a498868db32bdb7ed5326fb0115129ead3b1bc5aebdbe4917ad4a1b32'
SNAPSHOT_PRICE_COMPLETION_SHA256 = '53a5b07adf8d78976469134d5df83831661ed5d8d11fdc178a6580ab3c072c77'
WINDOW_CONTINUITY_SELECTED_WITNESS_SHA256 = '7db94da806f7c194eb9bfd46a05b6458d505f3b81f65e2868a678dba5119bbb5'
PRICE_COMPLETION_PORT = 'sentinel.feed.price_completion'
OPENING_REFUSAL_RECONCILER_SHA256 = '8359fdcd6195eb59b5bf57c9ce44f6a76522b9c69383b9a38dab64fcbd8783b2'
PREVIOUS_RECONCILER_SHA256 = '7fbb5db6585ec8a1e9c8690d7472188d1578fbc39b4d477b8f7394e0a7ce2de5'
SOURCE_SUCCESSOR_PORTS = {
    PRICE_COMPLETION_PORT: ('SOURCE_GUARD',
        'b5ae0d83885d6181df37bb4c70552fd2ddb4bf3484e22bfe1a722b7a8f0ff4eb'),
}
ALPACA_EXPECTED_KEY_LAYOUT_BEFORE_SHA256 = '783673e2d2733492c699034414295aa3e528b717eb82507ef03ef7d7fb6db0cd'
ALPACA_EXPECTED_KEY_LAYOUT_AFTER_SHA256 = 'f65ad0ebe82921cb280b446ac792bbb3079f7fa3021ce155ae365f15b2dc524d'
COMPACT_PRICE_READER = 'a055a619ec998b53147e5f198a053f4d3060c61178d0e551d1498e74759f5d49'
ROW_BACKED_PRICE_READER = '325b07f27a59946a83b53ba35eacf991945724a8e5d01fe63de5f4da3bff8d99'
ONE_TABLE_PRICE_MATCHER = 'b9986bb222f49b01a3b18b87442c717ab3d0e6dbb50b5c30530a962d60aa5ab7'
PREVIOUS_PRICE_MATCHER = 'a8d41f5f104ea864f7a090d6d9b20fb713de377e7ab9183150c70cf31e4fd978'
COMPACT_PRICE_STORAGE = {
    'sentinel.feed.acquisition_part_schema': '851d4366705bc3d814012b6e21cc62225536dbeb85da3d0775dedd5ddcf1b4de',
    'sentinel.feed.acquisition_parts': '354fcaf1008649b29f6171662e380caa063a6e32fa12b704fe7da3efb438b6c7',
    'sentinel.feed.compact_prices': '52a17dc94227cf465ac56163758cb3059c06b41cbd7fe11162226876b7a8166d',
    'sentinel.feed.rolling_contract': 'afd3e3ead4b35d4d5ccb21857bb2e02cbec235a081978c0e627b6c9a398293a8',
    'sentinel.feed.store': '5a8d79a26043416c8646887e9eef3b0d8a5917ed6c0e2efa430a00ab6262ddd8',
    'sentinel.feed.tickers_authority': 'a28aa756af9e9a52c224e77b6d624631dbe602ffd1420995f37855c919e61d00',
}
CLOSE_READINESS_COMPILERS = {
    'sentinel.core.rolling_inputs': '1c8984cf51bb8b02e6861e5494b11d6a022a4e6f39e2670985710deab755ee3a',
    'sentinel.feed.operational_snapshot': 'ff56fcc3ae0e98207bb2d0347afe74a8e09d5550a67bdd99ed207df9ddbc3d93',
    'sentinel.feed.rolling_store': 'bd5c1916d7f677454486299bdcc5835f9bda556fe203fa61e8b2e111b26b7a43',
}
DAILY_SESSION_COMPILERS = {
    'sentinel.core.window_features': ('4df17be5e45f22c2c52fe35d3b5f27ab545e11a632b91091efc02353c4aed90b',
        '48e94251d4b2df7f6f9876ba5699b28a71a84844f2715fc2290a6f7524550661'),
    'sentinel.core.window_material': ('a536881db1952fe479703bd53bbbb06ab5e0b6ff1a9275d008fccf3a28db585f',
        '3bd34707705bc97bd815d5da82d59ef2bcbd32e36a7e203851d7f5fff3361d76'),
}
DAILY_SESSION_STORAGE = {
    'sentinel.feed.rolling_store': '1af0c19730e73345245a791d736ff98eef78bab2e48e088bcf0cd94a834d32cf',
    'sentinel.feed.normalized_layout': '5952fb94d212d55b9a8f52254c82f4589df34ed51254fbcdbf63f095f87d051a',
    'sentinel.feed.read_contract': 'ac6a4c2b407f9f437b837c394fa1e25fdc3b5dd0849edaed9c2c4ed460567c01',
}


OPENING_SESSION_STORAGE = {
    **DAILY_SESSION_STORAGE,
    'sentinel.feed.rolling_store': '7dca4426c630fd0f8c124e3b1dc9d1457e0d96780e56e04888a45f70fdc0ccc1',
    'sentinel.feed.normalized_layout': 'c71243a8621e0c90a3cbe1f3fe658b304a0ab20adbc245395bec6af1b7090206',
}

CLOSE_ANCHOR_STORAGE = {
    **OPENING_SESSION_STORAGE,
    'sentinel.feed.normalized_layout': '1f1cf9d9921dcbf856157079e1c3c121f8415de73072a4838ce3bb640b6c1f5b',
}

# Two physical data readers acquire a scoped optimization. Recover the exact
# predecessor source before applying its existing economic compiler contracts.
_BROKER_READ_BASE = {
    'sentinel.feed.rolling_store': ('manifest', CLOSE_ANCHOR_STORAGE['sentinel.feed.rolling_store']),
    'sentinel.feed.operational_snapshot': ('_bound_and_manifest',
        '758282bc0bab1bc0692283fda7b6069c51a0eb2affb614be650396927ac26ca9'),
}
_BROKER_READ_SOURCES = {
    'sentinel.feed.broker_read_material': 'aece98164aff2daa9f8a77de76ce68f2ec8654621c909263e887b5eecd9c3a5b',
    'sentinel.feed.shadow_readiness_memo': 'd72c1bd4dbc273ffc3f059459b241692d1f5d40e47f9a50f600cad3455eae003',
    'sentinel.feed.readiness_scope': '5cc8b9d3e399c85b4fcbced003b6b413694ae56cd036ec0ee5051da49850ee1c',
    'sentinel.feed.rolling_contract': 'afd3e3ead4b35d4d5ccb21857bb2e02cbec235a081978c0e627b6c9a398293a8',
    'sentinel.prepared_opening_material': '6c7b520a71dd1609ee608660173ab39e2e605ce725545c46fa3e53c00372a8a3',
    'sentinel.operational_ddl_epoch': 'cdf5e06bd5b98e651c72b64601db31d5ca05736cc74d17efd3dfe7781dab204a',
    'sentinel.feed.normalized_layout': CLOSE_ANCHOR_STORAGE['sentinel.feed.normalized_layout'],
    'sentinel.feed.read_contract': CLOSE_ANCHOR_STORAGE['sentinel.feed.read_contract'],
}


class EconomicManifestRefused(ValueError):
    pass


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('ascii')


def _module_raw(name):
    import importlib
    module = importlib.import_module(name)
    return Path(module.__file__).resolve().read_bytes()


@lru_cache(maxsize=128)
def _syntax(module_name, raw):
    """Only immutable parse facts; fresh bytes, paths and verdicts stay outside."""
    tree = ast.parse(raw)
    nodes = tuple(ast.walk(tree))
    bindings = set()
    for node in tree.body:
        if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)):
            bindings.add(node.name)
        elif isinstance(node,(ast.Import,ast.ImportFrom)):
            bindings.update(alias.asname or (alias.name.split('.')[0] if isinstance(node,ast.Import)
                                             else alias.name) for alias in node.names)
        elif isinstance(node,(ast.Assign,ast.AnnAssign)):
            targets = node.targets if isinstance(node,ast.Assign) else [node.target]
            bindings.update(item.id for target in targets for item in ast.walk(target)
                            if isinstance(item,ast.Name) and isinstance(item.ctx,ast.Store))
    dynamic_names = {'__import__'}
    for node in nodes:
        if isinstance(node,ast.ImportFrom) and node.module in {'importlib','builtins'}:
            dynamic_names.update(alias.asname or alias.name for alias in node.names
                                 if alias.name in {'import_module','__import__'})
    result = []
    for node in nodes:
        if isinstance(node,ast.Call) and (
                isinstance(node.func,ast.Name) and node.func.id in dynamic_names
                or isinstance(node.func,ast.Attribute) and node.func.attr in {'import_module','__import__'}):
            raise EconomicManifestRefused('ECONOMIC_DYNAMIC_IMPORT_UNSUPPORTED:'+str(module_name))
        if isinstance(node,ast.Import):
            result.append(('import',None,0,tuple(alias.name for alias in node.names)))
        elif isinstance(node,ast.ImportFrom):
            result.append(('from',node.module or '',node.level,tuple(alias.name for alias in node.names)))
    return tuple(result),frozenset(bindings)


def _local_path(name):
    """Resolve source packages without executing an initializer for inspection."""
    if name == 'sentinel' or name.startswith('sentinel.'):
        root = Path(__file__).parent
    elif name == 'stock_strategy_shared' or name.startswith('stock_strategy_shared.'):
        from importlib.util import find_spec
        spec = find_spec('stock_strategy_shared')
        if spec is None or spec.origin is None:
            raise EconomicManifestRefused('ECONOMIC_SOURCE_PACKAGE_UNAVAILABLE:stock_strategy_shared')
        root = Path(spec.origin).resolve().parent
    else:
        return None
    return root.joinpath(*name.split('.')[1:])


def _package_dependencies(name):
    """Python executes existing ancestor initializers for every module import."""
    parts = name.split('.')
    result = set()
    for size in range(1,len(parts)):
        package = '.'.join(parts[:size])
        path = _local_path(package)
        if path is not None and (path/'__init__.py').is_file():
            result.add(package)
    return result


def local_imports(raw, *, module_name=None):
    """Resolve every declared local edge against the current module/path tree."""
    result = _package_dependencies(module_name) if module_name else set()
    for kind,base,level,names in _syntax(module_name,raw)[0]:
        if kind == 'import':
            result.update(name for name in names if _local_path(name) is not None)
        else:
            if level:
                if not module_name:
                    raise EconomicManifestRefused('ECONOMIC_RELATIVE_IMPORT_CONTEXT_REQUIRED')
                from importlib.util import resolve_name
                declaring = _local_path(module_name)
                if declaring is None:
                    raise EconomicManifestRefused('ECONOMIC_RELATIVE_IMPORT_CONTEXT_REQUIRED')
                package = (module_name if (declaring/'__init__.py').is_file()
                           and not declaring.with_suffix('.py').is_file()
                           else module_name.rsplit('.',1)[0])
                base = resolve_name('.'*level+base,package)
            base_path = _local_path(base)
            if base_path is not None:
                if base_path.with_suffix('.py').is_file():
                    result.add(base)
                else:
                    initializer = base_path/'__init__.py'
                    bindings = (_syntax(base,initializer.read_bytes())[1]
                                if initializer.is_file() else frozenset())
                    for name in names:
                        candidate = base_path / name
                        if candidate.with_suffix('.py').is_file() or (candidate/'__init__.py').is_file():
                            result.add(base+'.'+name)
                        elif name in bindings:
                            result.add(base)
                        else:
                            result.add(base+'.'+name)
    for name in tuple(result):
        result.update(_package_dependencies(name))
    result.discard(module_name)
    return sorted(result)


def manifest():
    raw = MANIFEST.read_bytes()
    if MANIFEST_SHA256 == '0'*64 or _sha(raw) != MANIFEST_SHA256:
        raise EconomicManifestRefused('ECONOMIC_MANIFEST_NOT_AUTHENTICATED')
    value = json.loads(raw)
    expected = {'schema','predecessor_revision','predecessor_data_semantics_sha256','predecessor_files',
                'pure_contracts','input_compilers','dependencies','operational_ports',
                'implementation_sha256','module_sha256'}
    if (set(value) != expected or value['schema'] != 'sentinel.economic-implementation/2'
            or value['predecessor_revision'] != PREDECESSOR
            or value['predecessor_data_semantics_sha256'] != PREDECESSOR_DATA_SEMANTICS_SHA256
            or set(value['pure_contracts']) & set(value['input_compilers'])
            or set(value['dependencies']) != set(value['pure_contracts']) | set(value['input_compilers'])):
        raise EconomicManifestRefused('ECONOMIC_MANIFEST_SHAPE_CHANGED')
    own, count = re.subn(rb"^MANIFEST_SHA256 = '[0-9a-f]{64}'$",
        b"MANIFEST_SHA256 = '"+b'0'*64+b"'",Path(__file__).read_bytes(),flags=re.M)
    if count != 1 or _sha(own) != value['module_sha256']:
        raise EconomicManifestRefused('ECONOMIC_MANIFEST_READER_CHANGED')
    files = {**value['pure_contracts'],**value['input_compilers']}
    ports = value['operational_ports']
    allowed_roles = {'STORAGE','SOURCE_IO','SOURCE_GUARD','RECOVERY','EXECUTION_ONLY','IDENTITY','DIAGNOSTICS'}
    external = {edge for edges in value['dependencies'].values() for edge in edges
                if (edge == 'sentinel' or edge.startswith('sentinel.')) and edge not in files}
    if (not isinstance(ports,dict) or set(ports) != external
            or any(role not in allowed_roles for role in ports.values())):
        raise EconomicManifestRefused('ECONOMIC_DEPENDENCY_UNCLASSIFIED')
    if (set(SOURCE_SUCCESSOR_PORTS) & (set(files) | set(ports))
            or any(role != 'SOURCE_GUARD' or not re.fullmatch('[0-9a-f]{64}', sha)
                   for role, sha in SOURCE_SUCCESSOR_PORTS.values())):
        raise EconomicManifestRefused('ECONOMIC_SUCCESSOR_PORT_UNCLASSIFIED')
    if (not files or any(not re.fullmatch(r'(?:sentinel|stock_strategy_shared)(?:\.[a-zA-Z_][a-zA-Z_0-9]*)*',name)
                         or not re.fullmatch('[0-9a-f]{64}',sha) for name,sha in files.items())
            or _sha(_canonical(files)) != value['implementation_sha256']):
        raise EconomicManifestRefused('ECONOMIC_IMPLEMENTATION_CLOSURE_CHANGED')
    return value


def _retired_source_profile():
    raw = Path(__file__).with_name('provider-retirement-economics.json').read_bytes()
    if _sha(raw) != RETIREMENT_SHA256:
        raise EconomicManifestRefused('ECONOMIC_SOURCE_RETIREMENT_CHANGED')
    return json.loads(raw)


def _reverse_source_edit(name, raw, delta):
    if _sha(raw) != delta['after']:
        return raw
    lines = raw.splitlines(keepends=True)
    for start, stop, replacement in reversed(delta['edits']):
        lines[start:stop] = [replacement.encode()]
    prior = b''.join(lines)
    if _sha(prior) != delta['before']:
        raise EconomicManifestRefused('ECONOMIC_PREDECESSOR_CHANGED:'+name)
    return prior


def previous_source(name, raw, profile=None):
    """Reverse reviewed edits for a byte-exact predecessor comparison."""
    profile = _retired_source_profile() if profile is None else profile
    delta = profile['reverse'].get(name)
    if delta is None:
        return raw
    successor = delta.get('successor')
    if successor is not None:
        if successor['before'] != delta['after']:
            raise EconomicManifestRefused('ECONOMIC_PREDECESSOR_CHANGED:'+name)
        raw = _reverse_source_edit(name, raw, successor)
    return _reverse_source_edit(name, raw, delta)


def wealth_core_source_hash(root):
    from sentinel.performance_source_basis import wealth_core_source_hash as predecessor_hash

    result = predecessor_hash(root)
    if result.get('hash') == 'af64a148dec7adc1c17b779b5b80cca4f34e54271959cfd459fe7d5ac8e0daf8':
        return {**result, 'hash': '8395c6af9c82c0c54e339d199edc3becdb80b4179d639319ef0b1570a7753b71'}
    return result


def page_contribution(module, raw, profile=None):
    from sentinel import physical_read_source_basis as predecessor

    if module != predecessor.ALPACA_PAGE_COMPILER:
        return predecessor.contribution(module, raw)
    if _sha(raw) == COMPACT_PRICE_READER:
        for name, expected in COMPACT_PRICE_STORAGE.items():
            if _sha(_module_raw(name)) != expected:
                raise EconomicManifestRefused('COMPACT_PRICE_STORAGE_CHANGED:' + name)
        return ROW_BACKED_PRICE_READER
    profile = _retired_source_profile() if profile is None else profile
    transition = profile['modules'].get(module, {})
    for port in transition.get('ports', ()):
        if _sha(_module_raw(port)) != profile['ports'][port]:
            return _sha(raw)
    prior = previous_source(module, raw, profile)
    witness = predecessor._profile()
    index_layout_only = _sha(raw) == ALPACA_EXPECTED_KEY_LAYOUT_AFTER_SHA256
    if witness is None or (not index_layout_only and _sha(prior) != witness['alpaca_page']['after']):
        return _sha(raw)
    approved = profile['page_reads']
    for path, digest in witness['alpaca_page']['read_files'].items():
        transition = approved[path]
        contents = Path(__file__).parent.joinpath(path).read_bytes()
        observed = _sha(contents)
        if path == 'feed/store.py' and observed == predecessor.PORTAL_RESERVATION_SHA256:
            observed = predecessor.contribution(predecessor.PORTAL_STORE_MODULE, contents)
        if transition['before'] != digest or observed not in (digest, transition['after']):
            return _sha(raw)
    return (ALPACA_EXPECTED_KEY_LAYOUT_BEFORE_SHA256 if index_layout_only
            else witness['alpaca_page']['before'])


def _before_broker_reads(compilers):
    name = 'sentinel.feed.operational_snapshot'
    source = compilers[name]
    # The exact selected-witness successor keeps its actual compiler identity.
    # Older snapshots still reconstruct the reviewed lineage/read predecessors.
    price_successor = _sha(source) == SNAPSHOT_PRICE_COMPLETION_SHA256
    if (price_successor and _sha(_module_raw(PRICE_COMPLETION_PORT)) !=
            SOURCE_SUCCESSOR_PORTS[PRICE_COMPLETION_PORT][1]):
        raise EconomicManifestRefused('PRICE_COMPLETION_SOURCE_CHANGED')
    new_import = b'    from sentinel import checkpoint_lineage_access, rolling_checkpoint\n'
    new_call = b'        if installed and not checkpoint_lineage_access.has_lineage(conn):\n'
    if new_import in source or new_call in source:
        if (_sha(_module_raw('sentinel.checkpoint_lineage_access')) !=
                'f0999853e9ce9ca7ec718c4f4ed52d5bf1e0e027c20daad86fd3d7fbf1329517'):
            raise EconomicManifestRefused('CLOSE_LINEAGE_SOURCE_CHANGED')
        if source.count(new_import) != 1 or source.count(new_call) != 1:
            raise EconomicManifestRefused('CLOSE_LINEAGE_PREDECESSOR_CHANGED')
        prior = source.replace(new_import, b'    from sentinel import rolling_checkpoint\n', 1).replace(
            new_call, b'        if installed and not rolling_checkpoint.lineage_names(conn):\n', 1)
        edges = set(local_imports(prior, module_name=name)) | {'sentinel.checkpoint_lineage_access'}
        if (not price_successor and
                (_sha(prior) != 'a2006149cd4448ce456f39e499720564e08ac2c9c6e38d783bf12f99a9d638dc'
                 or local_imports(source, module_name=name) != sorted(edges))):
            raise EconomicManifestRefused('CLOSE_LINEAGE_PREDECESSOR_CHANGED')
        if not price_successor:
            compilers = {**compilers, name: prior}
    marker = b'@broker_read_material.sealed\n'
    if not any(marker in compilers[name] for name in _BROKER_READ_BASE):
        return compilers
    if any(_sha(_module_raw(name)) != sha for name, sha in _BROKER_READ_SOURCES.items()):
        raise EconomicManifestRefused('BROKER_READ_MATERIAL_SOURCE_CHANGED')
    previous = dict(compilers)
    addition = b'from sentinel.feed import broker_read_material, '
    for name, (definition, sha) in _BROKER_READ_BASE.items():
        raw = compilers[name]
        if name == 'sentinel.feed.operational_snapshot' and price_successor:
            previous[name] = raw
            continue
        declaration = b'def ' + definition.encode('ascii') + b'('
        if raw.count(addition) != 1 or raw.count(marker + declaration) != 1:
            raise EconomicManifestRefused('BROKER_READ_MATERIAL_CALLER_CHANGED:' + name)
        old = raw.replace(addition, b'from sentinel.feed import ', 1).replace(marker + declaration, declaration, 1)
        edges = set(local_imports(old, module_name=name)) | {'sentinel.feed.broker_read_material'}
        if _sha(old) != sha or local_imports(raw, module_name=name) != sorted(edges):
            raise EconomicManifestRefused('BROKER_READ_MATERIAL_PREDECESSOR_CHANGED:' + name)
        previous[name] = old
    return previous


def identity(*, schema):
    from sentinel.physical_read_source_basis import contribution
    from sentinel import close_feed_source_basis, performance_source_basis, operation_read_source_basis
    value = manifest()
    expected = {**value['pure_contracts'],**value['input_compilers']}
    actual = {}
    profile = _retired_source_profile()
    retirement = profile['modules']
    port_digests = {name: _sha(_module_raw(name)) for name in profile['ports']}
    close_compilers = _before_broker_reads({
        name: _module_raw(retirement.get(name, {}).get('module', name))
        for name in CLOSE_READINESS_COMPILERS})
    exact_close_readiness = all(_sha(raw) == CLOSE_READINESS_COMPILERS[name]
                                for name, raw in close_compilers.items())
    daily_compilers = {name: _module_raw(name) for name in DAILY_SESSION_COMPILERS}
    exact_daily_session_reads = (
        all(_sha(raw) == DAILY_SESSION_COMPILERS[name][0] for name, raw in daily_compilers.items())
        and {name: _sha(close_compilers.get(name) or _module_raw(name)) for name in DAILY_SESSION_STORAGE}
        in (DAILY_SESSION_STORAGE, OPENING_SESSION_STORAGE, CLOSE_ANCHOR_STORAGE))
    for name in sorted(expected):
        transition = retirement.get(name)
        installed = transition['module'] if transition else name
        raw = (close_compilers.get(name) or daily_compilers.get(name)
               or _module_raw(installed))
        dependencies = local_imports(raw, module_name=installed)
        approved_edges = transition['dependencies'] if transition else value['dependencies'][name]
        if name == 'sentinel.feed.rolling_builder' and _sha(raw) == COMPACT_PRICE_READER:
            approved_edges = sorted(set(approved_edges) | {'sentinel.feed.compact_prices'})
        if name == close_feed_source_basis.MODULE and _sha(raw) == close_feed_source_basis.CONTENT_PROOF_COMPILER_SHA256:
            approved_edges = sorted(set(approved_edges) | {'sentinel.feed.action_coverage_material'})
        if (name == 'sentinel.feed.operational_snapshot'
                and _sha(raw) == SNAPSHOT_PRICE_COMPLETION_SHA256):
            approved_edges = sorted(set(approved_edges) | {
                'sentinel.checkpoint_lineage_access', 'sentinel.feed.broker_read_material',
                *SOURCE_SUCCESSOR_PORTS})
        if (name == 'sentinel.core.window_continuity'
                and _sha(raw) == WINDOW_CONTINUITY_SELECTED_WITNESS_SHA256):
            approved_edges = sorted(set(approved_edges) | {'sentinel.core.session'})
        if dependencies != approved_edges:
            raise EconomicManifestRefused('ECONOMIC_DEPENDENCY_CHANGED:'+name)
        if transition:
            if transition['contribution'] != expected[name]:
                raise EconomicManifestRefused('ECONOMIC_CONTRIBUTION_CHANGED:'+name)
            if any(port_digests[port] != profile['ports'][port] for port in transition['ports']):
                raise EconomicManifestRefused('ECONOMIC_PORT_CHANGED:'+name)
        if name == 'sentinel.feed.rolling_builder':
            actual[name] = page_contribution(name, raw, profile)
            continue
        if exact_close_readiness and name in close_compilers:
            actual[name] = expected[name]
            continue
        if exact_daily_session_reads and name in daily_compilers:
            actual[name] = DAILY_SESSION_COMPILERS[name][1]
            continue
        if exact_daily_session_reads and name == 'sentinel.feed.rolling_store':
            actual[name] = CLOSE_READINESS_COMPILERS[name]
            continue
        if transition:
            if name in profile['reverse']:
                raw = previous_source(name, raw, profile)
            elif (_sha(raw) == transition['after']
                    or (name == 'sentinel.feed.openfigi'
                        and _sha(raw) == OPENFIGI_TRANSPORT_SUCCESSOR_SHA256)):
                actual[name] = expected[name]
                continue
        if name == 'sentinel.execution.reconcile' and _sha(raw) == OPENING_REFUSAL_RECONCILER_SHA256:
            actual[name] = PREVIOUS_RECONCILER_SHA256
        elif name in performance_source_basis.BASELINES:
            actual[name] = performance_source_basis.contribution(name,raw)
        elif name in operation_read_source_basis.BASELINES:
            actual[name] = operation_read_source_basis.contribution(name,raw)
        elif name == close_feed_source_basis.MODULE:
            actual[name] = close_feed_source_basis.contribution(raw)
        elif name == 'sentinel.feed.alpaca_observation' and _sha(raw) == ONE_TABLE_PRICE_MATCHER:
            actual[name] = PREVIOUS_PRICE_MATCHER
        elif name == COMPACT_WINDOW_MODULE and _sha(raw) == COMPACT_WINDOW_SHA256:
            actual[name] = expected[name]
        elif name == 'sentinel.feed.operational_snapshot' and _sha(raw) == SNAPSHOT_ADMISSION_SHA256:
            actual[name] = expected[name]
        elif name == 'sentinel.feed.operational_snapshot' and _sha(raw) in {
                SNAPSHOT_RECOVERY_SHA256, SNAPSHOT_RETIRED_EDGE_SHA256}:
            actual[name] = SNAPSHOT_RECOVERY_PREDECESSOR_SHA256
        else:
            actual[name] = contribution(name,raw) if name in value['input_compilers'] else _sha(raw)
    implementation = _sha(_canonical(actual))
    data_semantics = (value['predecessor_data_semantics_sha256'] if actual == expected else implementation)
    return dict(schema=schema,files=[dict(module=name,sha256=sha) for name,sha in sorted(actual.items())],
        sha256=data_semantics,implementation_sha256=implementation,
        economic_implementation=dict(schema=value['schema'],manifest_sha256=MANIFEST_SHA256,
            predecessor_revision=PREDECESSOR,preserved_behavior=actual == expected))
