"""Maintenance lateness and recovery-proof expiry have distinct clocks."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import inspect
import textwrap

import pytest

from sentinel.panel import model, observer_codec, presentation
from tests.sentinel.test_backup_renewal_projection import copying


def overdue():
    values = copying()
    values.update(base_at=values['now']-timedelta(hours=29),
                  runtime_at=values['now']-timedelta(seconds=30),
                  runtime_valid_until=values['now']+timedelta(minutes=9),
                  maintenance_at=None, maintenance_proof=None)
    return values


def test_overdue_objective_is_reviewable_amber_with_original_chain_expiry():
    values = overdue(); original = deepcopy(values)
    row = model.backup_restore_row(**values)
    assert row.status == row.effective_status(values['now']) == model.WARN
    assert 'base backup exceeds 26h objective' in row.detail
    assert row.valid_until == values['runtime_valid_until']
    assert row.as_of == values['runtime_at'] and row.recovery is None
    panel = model.Panel(rows=[row], now=values['now'])
    health = presentation.dashboard_health(panel)
    assert health['color'] == 'amber'
    assert health['trading_continuity']['blocking_keys'] == []
    assert 'backup_restore' in health['trading_continuity']['warning_keys']
    assert presentation._current_health_fact(panel, 'backup_restore')
    packed = observer_codec.pack([row], [], observed_at=values['now'])
    assert observer_codec.row_from_observation(packed['rows'][0]) == row
    later = row.valid_until+timedelta(microseconds=1)
    assert row.effective_status(later) == model.FAIL
    assert model.backup_restore_row(**{**values, 'now': later}).status == model.FAIL
    assert values == original


def test_crossing_daily_objective_without_reobservation_warns_without_renewing_proof():
    values = overdue(); due = values['now']+timedelta(seconds=20)
    values['base_at'] = due-timedelta(hours=26)
    row = model.backup_restore_row(**values)
    assert row.status == row.effective_status(values['now']) == model.OK
    assert row.operational_fact.backup_objective_at == due
    assert row.valid_until == values['runtime_valid_until']
    assert row.effective_status(due+timedelta(microseconds=1)) == model.WARN
    assert row.effective_status(row.valid_until+timedelta(microseconds=1)) == model.FAIL


@pytest.mark.parametrize('fault', [
    'stale_chain', 'missing_chain', 'missing_base', 'missing_restore',
    'integrity', 'disabled', 'segments', 'base_identity', 'cluster',
    'marker', 'physical_only', 'old_restore', 'future_base', 'future_restore',
    'future_chain', 'failed_maintenance'])
def test_overdue_warning_never_masks_other_backup_failures(fault):
    values = overdue()
    if fault == 'stale_chain': values['runtime_valid_until'] = values['now']-timedelta(seconds=1)
    elif fault == 'missing_chain': values['runtime_at'] = None
    elif fault == 'missing_base': values['base_at'] = None
    elif fault == 'missing_restore': values['restore_at'] = None
    elif fault == 'integrity': values['runtime_proof']['wal_integrity'] = 'bad'
    elif fault == 'disabled': values['runtime_proof']['enabled'] = False
    elif fault == 'segments': values['runtime_proof']['wal_segments'] = 0
    elif fault == 'base_identity': values['runtime_proof']['base_backup'] = 'foreign'
    elif fault == 'cluster': values['runtime_proof']['system_identifier'] = 'foreign'
    elif fault == 'marker': values['base_proof'].pop('marker')
    elif fault == 'physical_only': values['restore_proof']['physical_only'] = True
    elif fault == 'old_restore': values['restore_at'] = values['now']-timedelta(days=32)
    elif fault.startswith('future_'):
        key = {'future_base': 'base_at', 'future_restore': 'restore_at', 'future_chain': 'runtime_at'}[fault]
        values[key] = values['now']+timedelta(minutes=1)
    else:
        progress = copying()['maintenance_proof']; progress['phase'] = 'FAILED'
        values.update(maintenance_proof=progress, maintenance_at=values['now'])
    row = model.backup_restore_row(**values)
    assert row.effective_status(values['now']) == model.FAIL


def test_restore_deadline_and_unrelated_current_stop_still_take_precedence():
    values = overdue()
    values['restore_at'] = values['now']-timedelta(days=31)+timedelta(seconds=10)
    row = model.backup_restore_row(**values)
    assert row.valid_until == values['now']+timedelta(seconds=10)
    panel = model.Panel(rows=[row, model.Row('broker', 'Broker', 'DOWN', model.FAIL)], now=values['now'])
    assert presentation.dashboard_health(panel)['color'] == 'red'
    assert 'broker' in presentation.health_facts(panel)['active']


@pytest.mark.parametrize('change', [
    {'status': model.FAIL}, {'required_current': False}, {'valid_until': None},
    {'as_of': None}, {'recovery': model.RecoveryEvidence(phase='OTHER', automatic=True)},
])
def test_consumer_requires_the_original_current_chain_contract(change):
    values = overdue(); row = replace(model.backup_restore_row(**values), **change)
    assert row.effective_status(values['now']) == model.FAIL


def test_chain_exclusivity_guard_has_an_executed_falsifier():
    code = textwrap.dedent(inspect.getsource(model.backup_restore_row))
    guard = "not failures or failures == ['base backup exceeds 26h objective']"
    assert guard in code
    namespace = dict(vars(model)); exec(code.replace(guard, 'True'), namespace)
    values = overdue(); values['runtime_proof']['enabled'] = False
    assert model.backup_restore_row(**values).status == model.FAIL
    assert namespace['backup_restore_row'](**values).status == model.WARN


def test_consumer_proof_expiry_guard_has_an_executed_falsifier():
    code = textwrap.dedent(inspect.getsource(model.Row.has_current_backup_chain))
    guard = 'and not self.is_stale(now)'
    assert guard in code
    namespace = dict(vars(model)); exec(code.replace(guard, ''), namespace)
    row = model.backup_restore_row(**overdue()); later = row.valid_until+timedelta(microseconds=1)
    assert not row.has_current_backup_chain(later)
    assert namespace['has_current_backup_chain'](row, later)
