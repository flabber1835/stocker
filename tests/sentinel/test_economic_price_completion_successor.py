"""The selected-witness publication successor has a new economic identity."""
from __future__ import annotations

import hashlib

import pytest

from sentinel import economic_manifest as economic
from tests.support import alpaca_coverage_source as historical


SNAPSHOT = 'sentinel.feed.operational_snapshot'
PROSPECTIVE_DATA_SEMANTICS = '45f931d2392b85f6f12b192684612d458bf5ab6c3a82bfdb2cc2def585581330'
PARITY_REPAIR_MODULES = frozenset({
    'sentinel.core.kernel', 'sentinel.core.session', 'sentinel.core.window_material'})


def test_exact_successor_contributes_actual_snapshot_bytes(monkeypatch):
    raw = economic._module_raw(SNAPSHOT)
    assert hashlib.sha256(raw).hexdigest() == economic.SNAPSHOT_PRICE_COMPLETION_SHA256
    assert hashlib.sha256(economic._module_raw(economic.PRICE_COMPLETION_PORT)).hexdigest() == (
        economic.SOURCE_SUCCESSOR_PORTS[economic.PRICE_COMPLETION_PORT][1])
    prior = economic._before_broker_reads({name: economic._module_raw(name)
                                           for name in economic._BROKER_READ_BASE})
    assert prior[SNAPSHOT] == raw
    assert hashlib.sha256(prior['sentinel.feed.rolling_store']).hexdigest() == (
        economic._BROKER_READ_BASE['sentinel.feed.rolling_store'][1])
    identity = economic.identity(schema='price-completion-economic-successor')
    files = {row['module']: row['sha256'] for row in identity['files']}
    assert files[SNAPSHOT] == economic.SNAPSHOT_PRICE_COMPLETION_SHA256
    assert identity['sha256'] == identity['implementation_sha256'] == (
        hashlib.sha256(economic._canonical(files)).hexdigest())
    original = economic._module_raw
    with monkeypatch.context() as change:
        change.setattr(economic, '_module_raw', lambda name:
                       historical.prior_parity_repair(name, original(name))
                       if name in PARITY_REPAIR_MODULES else original(name))
        predecessor = economic.identity(schema='price-completion-economic-successor')
    predecessor_files = {row['module']: row['sha256'] for row in predecessor['files']}
    assert predecessor['sha256'] == predecessor['implementation_sha256'] == PROSPECTIVE_DATA_SEMANTICS
    assert {name for name in files if files[name] != predecessor_files[name]} == PARITY_REPAIR_MODULES
    assert identity['sha256'] != historical.CURRENT_DATA_SEMANTICS
    assert identity['economic_implementation']['preserved_behavior'] is False


def test_unreviewed_parity_repair_source_changes_economic_identity(monkeypatch):
    original = economic._module_raw
    baseline = economic.identity(schema='price-completion-economic-successor')['sha256']
    target = 'sentinel.core.kernel'
    monkeypatch.setattr(economic, '_module_raw', lambda name:
                        original(name) + b'\n# unreviewed parity repair change\n'
                        if name == target else original(name))
    changed = economic.identity(schema='price-completion-economic-successor')
    assert changed['sha256'] == changed['implementation_sha256'] != baseline


def test_unreviewed_snapshot_cannot_inherit_exact_successor(monkeypatch):
    original = economic._module_raw
    monkeypatch.setattr(economic, '_module_raw', lambda name:
                        original(name) + b'\n# unreviewed successor\n' if name == SNAPSHOT
                        else original(name))
    with pytest.raises(economic.EconomicManifestRefused, match='PREDECESSOR_CHANGED'):
        economic.identity(schema='price-completion-economic-successor')


def test_changed_price_completion_port_refuses_before_economic_identity(monkeypatch):
    original = economic._module_raw
    monkeypatch.setattr(economic, '_module_raw', lambda name:
                        original(name) + b'\n# changed recovery guard\n'
                        if name == economic.PRICE_COMPLETION_PORT else original(name))
    with pytest.raises(economic.EconomicManifestRefused, match='PRICE_COMPLETION_SOURCE_CHANGED'):
        economic.identity(schema='price-completion-economic-successor')


def test_window_continuity_new_edge_requires_exact_reviewed_source(monkeypatch):
    original = economic._module_raw
    name = 'sentinel.core.window_continuity'
    assert hashlib.sha256(original(name)).hexdigest() == (
        economic.WINDOW_CONTINUITY_SELECTED_WITNESS_SHA256)
    monkeypatch.setattr(economic, '_module_raw', lambda module:
                        original(module) + b'\n# unreviewed continuity\n'
                        if module == name else original(module))
    with pytest.raises(economic.EconomicManifestRefused,
                       match='ECONOMIC_DEPENDENCY_CHANGED:sentinel.core.window_continuity'):
        economic.identity(schema='price-completion-economic-successor')


def test_successor_port_has_explicit_source_guard_role(monkeypatch):
    assert economic.SOURCE_SUCCESSOR_PORTS[economic.PRICE_COMPLETION_PORT][0] == 'SOURCE_GUARD'
    monkeypatch.setattr(economic, 'SOURCE_SUCCESSOR_PORTS', {
        economic.PRICE_COMPLETION_PORT: ('EXECUTION_ONLY',
            economic.SOURCE_SUCCESSOR_PORTS[economic.PRICE_COMPLETION_PORT][1])})
    with pytest.raises(economic.EconomicManifestRefused, match='ECONOMIC_SUCCESSOR_PORT_UNCLASSIFIED'):
        economic.manifest()
