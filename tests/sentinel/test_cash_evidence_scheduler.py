"""One guarded missing-amount retry for an installed and an active scheduler."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest

from sentinel.automation import service as scheduler, store
from sentinel.automation.model import NativeCashAmountWait, TickAction, TransientInfrastructureFailure
from sentinel.automation_resilience import RecoveryAutomationService
from sentinel.automation_runtime import ProductionAutomation
from sentinel.paper.model import NativeActivityPending
from sentinel.panel import model, presentation, retry_status
from tests.sentinel.test_automation_service import (
    conn, pg, config, enable, prepare_result, refresh_result, recovery_success,
    execution_success, AFTER_WEDNESDAY_CLOSE,
)
from tests.sentinel.test_panel_closing_preparation_health import (
    verified_calculation_panel, changed_history_panel, corrupt, NOW, OPEN,
)


@pytest.mark.parametrize('dual,operational,live,reason,typed', [
    (True, True, False, 'CASH_AMOUNT_PENDING', True),
    (False, True, False, 'CASH_AMOUNT_PENDING', False),
    (True, False, False, 'CASH_AMOUNT_PENDING', False),
    (True, True, True, 'CASH_AMOUNT_PENDING', False),
    (True, True, False, 'ACTIVITY_STREAM_INTERRUPTED', False),
])
def test_runtime_maps_only_the_qualified_missing_amount(dual, operational, live, reason, typed):
    runtime = object.__new__(ProductionAutomation)
    runtime._dual_run_enabled, runtime._operational_source_only, runtime._live_run_enabled = dual, operational, live
    result = runtime._native_activity_wait(NativeActivityPending(reason))
    assert (type(result) is NativeCashAmountWait) is typed
    assert isinstance(result, TransientInfrastructureFailure)


def test_cash_wait_keeps_its_type_across_the_real_child_protocol():
    kind = NativeCashAmountWait
    payload = dict(kind='error', name=kind.__name__, module=kind.__module__,
        qualname=kind.__qualname__, detail='CASH_AMOUNT_PENDING', reviewed=True)
    with pytest.raises(kind, match='CASH_AMOUNT_PENDING'):
        scheduler._decode_child_callback(json.dumps(payload).encode())


@pytest.mark.asyncio
async def test_running_scheduler_retries_durably_without_kill_and_resumes(conn):
    cfg = config().model_copy(update=dict(retry_base_seconds=300, retry_max_seconds=900))
    enable(conn, cfg)
    attempts, submissions = [], []
    def prepare(context):
        attempts.append(context.cycle.cycle_id)
        if len(attempts) <= 10:
            raise NativeCashAmountWait('CASH_AMOUNT_PENDING')
        return prepare_result(context)
    def execute(context):
        submissions.append(context.cycle.cycle_id)
        return execution_success(context)
    def service():
        return RecoveryAutomationService(config=cfg, holder_id='cash-worker',
            refresh=refresh_result, prepare=prepare, recover=recovery_success, execute=execute)
    active = service()
    now = AFTER_WEDNESDAY_CLOSE
    await active.tick(conn, now=now)
    await active.tick(conn, now=now)
    result = await active.tick(conn, now=now)
    original = result.cycle
    for _ in range(10):
        assert result.action is TickAction.RETRY_SCHEDULED
        assert result.cycle.failure_code == 'NativeCashAmountWait'
        assert result.cycle.next_wake_at-now <= timedelta(seconds=120)
        assert result.cycle.plan_id is None and submissions == []
        control = store.load_control(conn)
        assert control.enabled and not control.kill_switch_engaged
        now = result.cycle.next_wake_at
        active = service()  # A new Python scheduler cannot reset the durable obligation.
        result = await active.tick(conn, now=now)
        assert result.cycle.cycle_id == original.cycle_id
        assert result.cycle.execution_open_at == original.execution_open_at
    assert result.action is TickAction.PREPARED
    assert len(attempts) == 11 and submissions == []


def cash_cycle(**changes):
    from sentinel.feed import calendar
    opened, closed = calendar.session_window('2026-10-23')
    values = dict(state='RETRY_WAIT', retry_phase='PREPARE', plan_id=None,
        availability_retry_unbounded=True, callback_failure='TRANSIENT_INFRASTRUCTURE',
        failure_code='NativeCashAmountWait', failure_detail='CASH_AMOUNT_PENDING',
        exception_type=f'{NativeCashAmountWait.__module__}.{NativeCashAmountWait.__qualname__}',
        phase_attempt_count=1, phase_max_attempts=8, terminal_reason=None,
        decision_session='2026-10-22', effective_session='2026-10-23',
        prepare_at=NOW-timedelta(minutes=1), updated_at=NOW,
        next_wake_at=NOW+timedelta(seconds=30), execution_open_at=opened,
        execute_at=opened+timedelta(seconds=60), execution_close_at=closed,
        availability_retry_clocks_aware=True)
    return values | changes


def cash_panel():
    page = verified_calculation_panel()
    cycle = model.automation_cycle_row(installed=True, enabled=True, cycle_id='cash-cycle',
        **cash_cycle())
    step = replace(page.row('automation_step_prepare'), recovery=cycle.recovery,
        operational_fact=cycle.operational_fact, as_of=cycle.as_of)
    return replace(page, rows=[cycle if row.key == cycle.key else
        step if row.key == step.key else row for row in page.rows],
        activation_fee_wait=model.ActivationFeeWaitDisplay(
            datetime(2026, 10, 22).date(), NOW, NOW+timedelta(seconds=360), 'CASH_AMOUNT_PENDING', True))


def test_native_pending_amount_uses_normal_review_with_raw_cash_unverified():
    page = cash_panel()
    assert presentation.health_facts(page) == {'active': [], 'warnings': []}
    health = presentation.dashboard_health(page)
    assert health['color'] == 'green' and health['plan_readiness'] == 'pending'
    assert 'cash amount' in health['label'] and 'trading blocked' in health['label']
    assert page.row('paper_reconciliation').status == model.WARN
    assert page.row('paper_plan').paper_plan is None
    review = page.operator_review.model_copy(update=dict(head=2, reviewed_head=1, status='REVIEW'))
    assert presentation.dashboard_health(replace(page, operator_review=review))['color'] == 'amber'


@pytest.mark.parametrize('changes', [
    dict(failure_detail='guessed'), dict(failure_code='Other'), dict(plan_id='older-plan'),
    dict(phase_attempt_count=0), dict(phase_attempt_count=True), dict(next_wake_at=OPEN),
    dict(retry_phase='EXECUTE'), dict(availability_retry_unbounded=False),
    dict(execution_open_at=OPEN+timedelta(seconds=1)), dict(availability_retry_clocks_aware=False),
    dict(terminal_reason='EXPIRED'), dict(updated_at=NOW.replace(tzinfo=None)),
])
def test_unproved_cash_retries_never_acquire_expected_work(changes):
    assert not retry_status.project_cycle_recovery(cash_cycle(**changes)).availability


@pytest.mark.parametrize('fault', ['kill', 'source_error', 'duplicate', 'normal_release',
    'mismatch', 'paper_unknown', 'paper_expired', 'paper_undated', 'paper_unbounded',
    'typed_history', 'other_warning', 'broker_wait'])
def test_cash_wait_cannot_hide_other_current_conditions(fault):
    assert presentation.dashboard_health(corrupt(cash_panel(), fault))['color'] != 'green'


def test_cash_wait_expires_at_its_original_opening():
    assert presentation.dashboard_health(replace(cash_panel(), now=OPEN))['color'] != 'green'


def test_cash_wait_requires_its_independently_current_observation():
    page = cash_panel()
    assert presentation.dashboard_health(replace(page, activation_fee_wait=None))['color'] != 'green'
    assert presentation.dashboard_health(replace(page, now=page.activation_fee_wait.valid_until))['color'] != 'green'


def test_pending_amount_runtime_publication_is_bound_to_the_actual_cycle(monkeypatch):
    from sentinel import activation_fee_wait
    runtime = object.__new__(ProductionAutomation)
    runtime._dual_run_enabled = runtime._operational_source_only = True
    runtime._live_run_enabled = False
    cycle = SimpleNamespace(plan_id=None, decision_session=datetime(2026, 10, 22).date(),
        execution_open_at=OPEN, certificate_sha256='a'*64)
    published = []
    monkeypatch.setattr(activation_fee_wait, 'publish_owned', lambda conn, **kwargs: published.append((conn, kwargs)))
    connection = object()
    permit = SimpleNamespace(control_generation=8, holder_id='worker', fence_token=9)
    result = runtime._native_activity_wait(NativeActivityPending('CASH_AMOUNT_PENDING'),
        conn=connection, cycle=cycle, permit=permit, certificate_sha256='b'*64)
    assert type(result) is NativeCashAmountWait
    assert published[0][1]['certificate_sha256'] == 'b'*64, 'current authority must own the new observation'
    assert cycle.certificate_sha256 == 'a'*64
    assert published == [(connection, dict(decision_session=cycle.decision_session, deadline=OPEN,
        certificate_sha256='b'*64, reason='CASH_AMOUNT_PENDING', scheduler_owned=True,
        scheduler_owner=(8, 'worker', 9)))]


def test_already_active_plan_bound_cash_wait_preserves_regular_retry(monkeypatch):
    from sentinel import activation_fee_wait
    runtime = object.__new__(ProductionAutomation)
    runtime._dual_run_enabled = runtime._operational_source_only = True
    runtime._live_run_enabled = False
    monkeypatch.setattr(activation_fee_wait, 'publish_owned',
        lambda *_a, **_kw: pytest.fail('plan-bound retry acquired a preparation witness'))
    cycle = SimpleNamespace(plan_id='existing-plan', decision_session=datetime(2026, 10, 22).date(),
        execution_open_at=OPEN, certificate_sha256='a'*64)
    permit = SimpleNamespace(control_generation=8, holder_id='worker', fence_token=9)
    result = runtime._native_activity_wait(NativeActivityPending('CASH_AMOUNT_PENDING'),
        conn=object(), cycle=cycle, permit=permit, certificate_sha256='b'*64)
    assert type(result) is TransientInfrastructureFailure


def test_plan_bound_cash_type_guard_falsifier(monkeypatch):
    import inspect
    import textwrap
    from sentinel import automation_runtime
    original = textwrap.dedent(inspect.getsource(ProductionAutomation._native_activity_wait))
    mutant = original.replace('and (cycle is None or cycle.plan_id is None)', '')
    assert mutant != original
    namespace = {}
    exec(compile(mutant, '<removed-planless-cash-guard>', 'exec'), automation_runtime.__dict__, namespace)
    monkeypatch.setattr(ProductionAutomation, '_native_activity_wait', namespace['_native_activity_wait'])
    with pytest.raises(pytest.fail.Exception, match='plan-bound retry acquired'):
        test_already_active_plan_bound_cash_wait_preserves_regular_retry(monkeypatch)


def test_originating_certificate_cannot_replace_current_observation_authority(monkeypatch):
    import inspect, textwrap
    from sentinel import automation_runtime
    source = textwrap.dedent(inspect.getsource(ProductionAutomation._native_activity_wait))
    mutant = source.replace('certificate_sha256=certificate_sha256,',
                            'certificate_sha256=cycle.certificate_sha256,')
    assert mutant != source
    namespace = {}
    exec(compile(mutant, '<wrong-cash-observation-authority>', 'exec'), automation_runtime.__dict__, namespace)
    monkeypatch.setattr(ProductionAutomation, '_native_activity_wait', namespace['_native_activity_wait'])
    with pytest.raises(AssertionError, match='current authority'):
        test_pending_amount_runtime_publication_is_bound_to_the_actual_cycle(monkeypatch)


def test_removed_current_source_guard_is_detected(monkeypatch):
    original = presentation._preparation_inputs_current
    monkeypatch.setattr(presentation, '_preparation_inputs_current', lambda panel: True)
    page = changed_history_panel(cash_panel(), 'feed', status=model.UNKNOWN)
    # Independent raw rows still forbid green when one positive predicate is broken.
    assert presentation.dashboard_health(page)['color'] != 'green'
    monkeypatch.setattr(presentation, '_preparation_inputs_current', original)


def test_missing_amount_type_guard_falsifier(monkeypatch):
    monkeypatch.setattr(ProductionAutomation, '_native_activity_wait',
        lambda self, exc: NativeCashAmountWait(str(exc)))
    with pytest.raises(AssertionError):
        test_runtime_maps_only_the_qualified_missing_amount(True, True, True, 'CASH_AMOUNT_PENDING', False)


@pytest.mark.parametrize('fault', [None, 'command', 'mode', 'session', 'certificate'])
def test_pending_adoption_keeps_exact_retained_plan_renewal_guards(monkeypatch, fault):
    from sentinel import activation_fee_wait
    from sentinel.panel import read_projection
    wait = activation_fee_wait.ActivationFeeWait(datetime(2026, 10, 22).date(), NOW, OPEN,
        NOW+timedelta(seconds=360), 'c'*64, 9, 'CASH_AMOUNT_PENDING', True)
    monkeypatch.setattr(activation_fee_wait, 'read_owned', lambda *_, **__: wait)
    basis = SimpleNamespace(session='2026-10-22', target_core_exposure=Decimal('.55'), observed_at=NOW)
    plan = dict(decision_session='2026-10-22', effective_session='2026-10-23',
        rollout_version=2, rollout_certificate_sha256='b'*64, rollout_mode='CONTROLLER',
        target_exposure=Decimal('.55'), plan_id='sentinel-'+'a'*64)
    rollout = dict(version=3, mode='CONTROLLER', certificate_sha256='c'*64)
    if fault == 'mode': rollout['mode'] = 'PINNED_1_00'
    elif fault == 'session': plan['decision_session'] = '2026-10-21'
    elif fault == 'certificate': rollout['certificate_sha256'] = 'd'*64
    proof = (True, True, True, True, fault != 'command')
    connection = SimpleNamespace(execute=lambda *_, **__: SimpleNamespace(fetchone=lambda: proof))
    result = read_projection._activation_renewal_exposure(connection,
        [SimpleNamespace(key='book', shadow_projection=basis)], SimpleNamespace(plan=plan, rollout=rollout),
        now=NOW, valid_until=OPEN)
    if fault is not None:
        assert result is None
    else:
        assert result.status == model.WARN and result.operational_fact.state == 'NOT_ADOPTED'
        assert result.valid_until == wait.valid_until and 'NOT ADOPTED' in result.value


@pytest.mark.parametrize('state', ['RETRY_WAIT', 'PREPARING', 'DISCOVERED'])
@pytest.mark.parametrize('available', [False, True])
def test_real_mirror_projection_preserves_history_during_owned_cash_wait(monkeypatch, state, available):
    from sentinel import activation_fee_wait, informational_paper_mirror
    from sentinel.panel import sources, mirror_history
    wait = activation_fee_wait.ActivationFeeWait(datetime(2026, 10, 22).date(), NOW, OPEN,
        NOW+timedelta(seconds=360), 'c'*64, 9, 'CASH_AMOUNT_PENDING', True)
    monkeypatch.setattr(activation_fee_wait, 'read_owned', lambda *_, **__: wait if available else None)
    for name in ('_scheduled_preopen_mirror', '_in_progress_paper_mirror', '_completed_postopen_mirror'):
        monkeypatch.setattr(sources, name, lambda *_, **__: None)
    monkeypatch.setattr(mirror_history, 'detail', lambda *_, **__: 'Recorded historical mismatch remains. ')
    monkeypatch.setattr(sources, 'datetime', SimpleNamespace(now=lambda _: NOW))
    row = sources._scheduled_paper_mirror(None, dict(state=state, decision_session='2026-10-22'),
        None, '2026-10-22', dict(status=informational_paper_mirror.MISMATCH, historical_mismatch_count=1))
    assert model.activation_fee_paper_pending(row) is available
    assert 'historical mismatch' in row.detail
