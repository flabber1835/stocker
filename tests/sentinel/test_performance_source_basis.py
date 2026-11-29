"""Exact refactor witnesses, authenticated from complete verified-main sources."""
import hashlib
import importlib
import inspect
import json
from pathlib import Path

import pytest

from sentinel import economic_manifest, identity, performance_source_basis as basis
from tests.support import alpaca_coverage_source as alpaca_coverage


# Independently read with git show c585b7f:<path> | sha256sum before sealing.
BASELINES = {
    'sentinel.core.session': '221a20b69eb3ad0dc877bec7789de608fe85dc6397891b8c9060bbd1f66717e8',
    'sentinel.feed.universe': '48fd9b18b13433c51c0e9e7d9e981e42620e2792ef6b3bcbc3dd233261c1080c',
    'stock_strategy_shared.wealth_core.feed': 'afa9324811921271a139500764aee19b85dec96f9a499d392c12f25f97e6ee32',
}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def replace_once(raw, current, previous):
    assert raw.count(current) == 1
    return raw.replace(current, previous, 1)


def reviewed_main_source(module, raw):
    """Undo only the selected identity/price split to verified main bytes."""
    raw = alpaca_coverage.prior_parity_repair(module, raw)
    if module == 'sentinel.core.session':
        assert sha(raw) == '00d3e7243fe09c31a2ed88ec43357518b98bd82576d247710260bb055950fa72'
        raw = replace_once(raw,
            b'    """Retained identities, including cooldown-only no-reentry memory."""\n'
            b'    protected = _price_dependent_security_ids(wealth_core, pending)\n'
            b'    protected.update(str(sid) for sid in (wealth_core.get("security_cooldowns") or {})\n'
            b'                     if str(sid))\n'
            b'    return protected\n\n\n'
            b'def _price_dependent_security_ids(wealth_core: Mapping,\n'
            b'                                  pending: Sequence[Mapping]) -> set[str]:\n'
            b'    """Economic state that needs a published price history and signal anchor."""\n'
            b'    protected: set[str] = set()\n',
            b'    """Security anchors/cached marks whose next transition can still matter."""\n'
            b'    protected: set[str] = set()\n')
        raw = replace_once(raw,
            b'    for field_name in (\n            "unresolved_terminals",\n',
            b'    for field_name in (\n            "security_cooldowns", "unresolved_terminals",\n')
        raw = replace_once(raw,
            b'def _feed_to_dict(feed: Feed, protected_security_ids: set[str],\n'
            b'                  *, excluded_security_ids: set[str] | None = None) -> dict:\n'
            b'    excluded = excluded_security_ids or set()\n',
            b'def _feed_to_dict(feed: Feed, protected_security_ids: set[str]) -> dict:\n')
        raw = replace_once(raw,
            b'        "series": {sid: vars(s) for sid, s in sorted(feed.series.items())\n'
            b'                   if sid not in excluded}},\n',
            b'        "series": {sid: vars(s) for sid, s in sorted(feed.series.items())}},\n')
        assert sha(raw) == 'c853d831f23ea87deb2aaebd8b504a1b02ab5aba81d3f8d512bd0a392e8665ee'
    elif module == 'sentinel.core.window_material':
        assert sha(raw) == 'e346461d6101792f1cbe474c655effd7eb413b995ebaef22f0f88e8f9bee2400'
        raw = replace_once(raw,
            b'from sentinel.core.session import _price_dependent_security_ids\n',
            b'from sentinel.core.session import _path_dependent_security_ids\n')
        raw = replace_once(raw,
            b'    ids = _price_dependent_security_ids(prior.wealth_core, prior.pending)\n',
            b'    ids = _path_dependent_security_ids(prior.wealth_core, prior.pending)\n')
        assert sha(raw) == 'a536881db1952fe479703bd53bbbb06ab5e0b6ff1a9275d008fccf3a28db585f'
    else:
        raise AssertionError(module)
    return raw


@pytest.mark.parametrize('module', ['sentinel.core.session', 'sentinel.core.window_material'])
def test_reviewed_main_source_refuses_unreviewed_parity_neighbor(module):
    current = Path(importlib.import_module(module).__file__).read_bytes()
    reviewed_main_source(module, current)
    with pytest.raises(AssertionError, match='unreviewed activation parity successor'):
        reviewed_main_source(module, current + b'\n# unrelated edit\n')


def predecessor_source(module, raw):
    """Undo only the documented copy/index changes, then authenticate all bytes."""
    if module == 'sentinel.core.session':
        raw = replace_once(raw,
            b'        # Public serialization deep-copies each bounded series below. Borrow\n'
            b'        # retained arrays here so the same history is not copied twice.\n'
            b'        raw["feed"] = _bounded_feed_dict(raw["feed"], protected, _copy_arrays=False)\n',
            b'        raw["feed"] = _bounded_feed_dict(raw["feed"], protected, _copy_arrays=_copy_feed)\n')
    elif module == 'sentinel.feed.universe':
        raw = replace_once(raw, b'        self._by_security: dict[str, list[Listing]] = {}\n', b'')
        raw = replace_once(raw, b'            self._by_security.setdefault(l.permaticker, []).append(l)\n', b'')
        raw = replace_once(raw,
            b'        symbols = {item.ticker.upper() for item in self._by_security.get(security_id, ())\n'
            b'                   if item.covers(session)}\n',
            b'        symbols = {ticker for ticker, listings in self._by_ticker.items()\n'
            b'                   if any(item.permaticker == security_id and item.covers(session)\n'
            b'                          for item in listings)}\n')
    elif module == 'stock_strategy_shared.wealth_core.feed':
        raw = replace_once(raw, b'from functools import cached_property\n', b'')
        raw = replace_once(raw, b'        return self.signal_closes[-length:]\n',
                           b'        return list(self.signal_closes[-length:])\n')
        raw = replace_once(raw,
            b'    eligibility: dict[str, EligibilityResult]\n\n'
            b'    @cached_property\n'
            b'    def signal_windows(self) -> dict[str, list[float]]:\n'
            b'        """Filtered compatibility view; strategy inputs keep positional gaps."""\n'
            b'        return {bar.security_id: [close for close in bar.closes if close is not None]\n'
            b'                for bar in self.security_bars}\n',
            b'    signal_windows: dict[str, list[float]]\n'
            b'    eligibility: dict[str, EligibilityResult]\n')
        raw = replace_once(raw,
            b'                security_bars,\n'
            b'                {b.security_id: EligibilityResult(\n',
            b'                security_bars,\n'
            b'                {b.security_id: [c for c in b.closes if c is not None]\n'
            b'                 for b in security_bars},\n'
            b'                {b.security_id: EligibilityResult(\n')
        raw = replace_once(raw,
            b'        daily = [to_daily_bar(b, self.series[b.security_id]) for b in visible]\n'
            b'        sec_bars: list[SecurityBar] = []\n',
            b'        daily = [to_daily_bar(b, self.series[b.security_id]) for b in visible]\n'
            b'        windows: dict[str, list[float]] = {}\n'
            b'        sec_bars: list[SecurityBar] = []\n')
        raw = replace_once(raw, b'            signal_window = s.signal_window()\n',
            b'            signal_window = s.signal_window()\n'
            b'            w = [c for c in signal_window if c is not None]\n'
            b'            windows[b.security_id] = w\n')
        raw = replace_once(raw, b'                                 security_bars=sec_bars,\n',
            b'                                 security_bars=sec_bars, signal_windows=windows,\n')
    else:
        raise AssertionError(module)
    assert sha(raw) == BASELINES[module]
    return raw


@pytest.mark.parametrize('module', sorted(BASELINES))
def test_complete_predecessor_module_reconstructs_independently_verified_bytes(module):
    raw = Path(importlib.import_module(module).__file__).read_bytes()
    if module == 'sentinel.core.session':
        raw = reviewed_main_source(module, raw)
    raw = economic_manifest.previous_source(module, raw)
    predecessor_source(module, raw)
    with pytest.raises(AssertionError):
        predecessor_source(module, raw + b'\n# neighboring economic edit\n')


@pytest.mark.parametrize('module', sorted(BASELINES))
def test_only_complete_recognized_candidate_bytes_preserve_contribution(module):
    current = Path(importlib.import_module(module).__file__).read_bytes()
    raw = reviewed_main_source(module, current) if module == 'sentinel.core.session' else current
    raw = economic_manifest.previous_source(module, raw)
    assert basis.contribution(module, raw) == BASELINES[module]
    if module == 'sentinel.core.session':
        assert basis.contribution(module, current) == sha(current) != BASELINES[module]
    changed = raw + b'\n# unreviewed neighboring edit\n'
    assert basis.contribution(module, changed) == sha(changed)


def test_unrecognized_module_never_inherits_known_candidate_contribution():
    raw = Path(importlib.import_module('sentinel.core.session').__file__).read_bytes()
    assert basis.contribution('sentinel.core.unreviewed', raw) == sha(raw)


def test_compact_window_successor_keeps_distinct_identity_and_historical_contract(monkeypatch):
    module = 'sentinel.core.window_material'
    current = Path(importlib.import_module(module).__file__).read_bytes()
    raw = reviewed_main_source(module, current)
    historical = '3bd34707705bc97bd815d5da82d59ef2bcbd32e36a7e203851d7f5fff3361d76'
    assert economic_manifest.manifest()['pure_contracts'][module] == historical

    def contribution():
        identity = economic_manifest.identity(schema='compact-window-qualification')
        return next(item['sha256'] for item in identity['files'] if item['module'] == module)

    assert contribution() == sha(current) != historical
    edited = current + b'\n# neighboring source change\n'
    read = economic_manifest._module_raw
    monkeypatch.setattr(economic_manifest, '_module_raw', lambda name: edited if name == module else read(name))
    assert contribution() == sha(edited)


def test_tampered_profile_bytes_refuse(monkeypatch, tmp_path):
    path = tmp_path / 'profile.json'
    path.write_bytes(basis.PROFILE.read_bytes() + b' ')
    monkeypatch.setattr(basis, 'PROFILE', path)
    with pytest.raises(ValueError, match='WITNESS_CHANGED'):
        basis._profile()


@pytest.mark.parametrize('change', ['schema', 'authority', 'revision', 'checker',
                                   'missing', 'extra', 'before', 'after', 'member-shape'])
def test_profile_contract_refuses_even_if_outer_byte_pin_is_replaced(monkeypatch, tmp_path, change):
    value = json.loads(basis.PROFILE.read_bytes())
    member = value['modules']['sentinel.core.session']
    if change == 'schema':
        value['schema'] = 'foreign/1'
    elif change == 'authority':
        value['authority_effect'] = 'BROKER'
    elif change == 'revision':
        value['base_revision'] = 'a'*40
    elif change == 'checker':
        value['module_sha256'] = 'a'*64
    elif change == 'missing':
        value['modules'].pop('sentinel.feed.universe')
    elif change == 'extra':
        value['modules']['sentinel.core.unreviewed'] = dict(member)
    elif change == 'before':
        member['before'] = 'a'*64
    elif change == 'after':
        member['after'] = 'malformed'
    else:
        member['extra'] = None
    raw = json.dumps(value).encode()
    path = tmp_path / 'profile.json'
    path.write_bytes(raw)
    monkeypatch.setattr(basis, 'PROFILE', path)
    monkeypatch.setattr(basis, 'PROFILE_SHA256', sha(raw))
    with pytest.raises(ValueError, match='PERFORMANCE_SOURCE_'):
        basis._profile()


def test_duplicate_profile_keys_refuse_even_with_matching_byte_pin(monkeypatch, tmp_path):
    raw = basis.PROFILE.read_bytes()
    raw = replace_once(raw, b'"authority_effect": "NONE",',
                       b'"authority_effect": "NONE", "authority_effect": "NONE",')
    path = tmp_path / 'profile.json'
    path.write_bytes(raw)
    monkeypatch.setattr(basis, 'PROFILE', path)
    monkeypatch.setattr(basis, 'PROFILE_SHA256', sha(raw))
    with pytest.raises(ValueError, match='DUPLICATE_KEY'):
        basis._profile()


def test_full_runtime_package_hash_remains_actual_and_unknown_wealth_edits_move_strategy(tmp_path):
    root = tmp_path / 'wealth_core'
    root.mkdir()
    module = 'stock_strategy_shared.wealth_core.feed'
    raw = economic_manifest.previous_source(module, Path(importlib.import_module(module).__file__).read_bytes())
    (root / 'feed.py').write_bytes(raw)
    (root / 'engine.py').write_bytes(b'unchanged = True\n')
    framed = b'engine.py\0' + sha((root / 'engine.py').read_bytes()).encode() + b'\n'
    actual = sha(framed + b'feed.py\0' + sha(raw).encode() + b'\n')
    previous = sha(framed + b'feed.py\0' + sha(predecessor_source(module, raw)).encode() + b'\n')

    assert identity.source_hash(root)['hash'] == actual != previous
    assert basis.wealth_core_source_hash(root)['hash'] == previous
    (root / 'engine.py').write_bytes(b'unchanged = False\n')
    assert identity.source_hash(root)['hash'] != actual
    assert basis.wealth_core_source_hash(root)['hash'] != previous
    (root / 'feed.py').write_bytes(raw + b'\n# unreviewed feed bytes\n')
    assert basis.wealth_core_source_hash(root) == identity.source_hash(root)


def test_feed_refactor_keeps_all_canonical_golden_outputs_and_seven_hashes():
    from stock_strategy_shared.wealth_core import feed
    from stock_strategy_shared.wealth_core.golden import golden_scenario
    from stock_strategy_shared.wealth_core.run import run_with_hashes

    raw = predecessor_source('stock_strategy_shared.wealth_core.feed',
                             economic_manifest.previous_source('stock_strategy_shared.wealth_core.feed',
                                                               Path(feed.__file__).read_bytes()))
    namespace = dict(vars(feed))
    exec(compile(raw, '<verified-main-feed>', 'exec'), namespace)
    scenario = golden_scenario()
    values = []
    for constructor in (namespace['Feed'], feed.Feed):
        result, hashes = run_with_hashes(
            sessions=scenario.sessions, bars_by_session=scenario.bars_by_session,
            meta=scenario.meta, starting_cash=scenario.starting_cash,
            terminal_events=scenario.terminal_events, feed=constructor(scenario.meta))
        values.append((result.to_dict(), hashes.to_dict()))
    assert values[0] == values[1]


def test_new_source_dependencies_still_refuse_before_mapping(monkeypatch):
    original = economic_manifest._module_raw
    monkeypatch.setattr(economic_manifest, '_module_raw', lambda name:
        original(name) + b'\nimport sentinel.feed.store\n'
        if name == 'sentinel.core.session' else original(name))
    with pytest.raises(economic_manifest.EconomicManifestRefused, match='ECONOMIC_DEPENDENCY_CHANGED'):
        economic_manifest.identity(schema='refactor-qualification')


def test_removed_complete_candidate_guard_is_detected(monkeypatch):
    text = inspect.getsource(basis.contribution)
    guard = "actual == record['after']"
    assert text.count(guard) == 1
    namespace = {}
    exec(compile(text.replace(guard, 'True'), '<source-guard-falsifier>', 'exec'),
         basis.__dict__, namespace)
    monkeypatch.setattr(basis, 'contribution', namespace['contribution'])
    with pytest.raises(AssertionError):
        test_only_complete_recognized_candidate_bytes_preserve_contribution('sentinel.core.session')


@pytest.mark.parametrize('guard,change', [
    ("or set(value['modules']) != set(BASELINES)", 'missing'),
    ("or record['before'] != BASELINES[name]", 'before'),
    ("or value['module_sha256'] != _sha(normalized)", 'checker'),
])
def test_removed_witness_contract_guards_are_detected(monkeypatch, tmp_path, guard, change):
    text = inspect.getsource(basis._profile)
    assert text.count(guard) == 1
    namespace = {}
    exec(compile(text.replace(guard, 'or False'), '<witness-contract-falsifier>', 'exec'),
         basis.__dict__, namespace)
    monkeypatch.setattr(basis, '_profile', namespace['_profile'])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_profile_contract_refuses_even_if_outer_byte_pin_is_replaced(monkeypatch, tmp_path, change)


def test_removed_witness_byte_pin_is_detected(monkeypatch, tmp_path):
    text = inspect.getsource(basis._profile)
    guard = "PROFILE_SHA256 == '0'*64 or _sha(raw) != PROFILE_SHA256"
    assert text.count(guard) == 1
    namespace = {}
    exec(compile(text.replace(guard, 'False'), '<witness-byte-falsifier>', 'exec'),
         basis.__dict__, namespace)
    monkeypatch.setattr(basis, '_profile', namespace['_profile'])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_tampered_profile_bytes_refuse(monkeypatch, tmp_path)

def test_complete_installed_wealth_package_only_preserves_the_reviewed_tree(tmp_path, monkeypatch):
    import shutil
    from sentinel.core import decision
    from sentinel.strategy import production_strategy

    installed = Path(decision.wealth_core_package.__file__).resolve().parent
    copy = tmp_path / installed.name
    shutil.copytree(installed, copy, ignore=shutil.ignore_patterns('__pycache__'))
    monkeypatch.setattr(decision.wealth_core_package, '__file__', str(copy/'__init__.py'))
    _, before = production_strategy()
    # Independent commitment of the pre-retirement package, including its
    # previously approved feed-refactor contribution.
    released = '8395c6af9c82c0c54e339d199edc3becdb80b4179d639319ef0b1570a7753b71'
    assert before['wealth_core_source_sha256'] == economic_manifest.wealth_core_source_hash(copy)['hash'] == released
    assert identity.source_hash(copy)['hash'] != released
    neighbor = copy/'terminal.py'
    neighbor.write_bytes(neighbor.read_bytes() + b'\n# unreviewed terminal change\n')
    _, changed = production_strategy()
    assert changed['wealth_core_source_sha256'] != released
    assert changed['wealth_core_source_sha256'] == basis.wealth_core_source_hash(copy)['hash']
    assert {k: v for k, v in changed.items() if k != 'wealth_core_source_sha256'} == {
        k: v for k, v in before.items() if k != 'wealth_core_source_sha256'}
