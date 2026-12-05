"""Display-only recovery for durably classified source/infrastructure waits."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
import re

from sentinel.automation.model import (
    BackupProofBusyReason,
    ExecutionEntryBackupBusy,
    NativeCashAmountWait,
    NativeFeePostingWait,
    PreflightPublicationPinUnavailable,
    ProtectedDayWait,
)
from sentinel.operational_status import RecoveryEvidence


_EXCEPTION_TYPE = re.compile(r'[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+')


def _aware(value) -> bool:
    return isinstance(value, datetime) and value.utcoffset() is not None


def _closing_data_recovery(cycle: Mapping, recovery: RecoveryEvidence) -> RecoveryEvidence:
    """Bind the positive typed diagnostic to this saved cycle and its clocks."""
    from sentinel.automation.closing_data_notifications import quiet_event

    try:
        if not quiet_event(cycle, state=cycle.get('state')):
            return recovery
        diagnostic = cycle['diagnostic']
        if any(cycle.get(field) != diagnostic.get(field)
               for field in ('retry_phase', 'callback_failure', 'exception_type')):
            return recovery
        marker = diagnostic['closing_data_wait']
        if any(marker[field] != cycle.get(field)
               for field in ('decision_session', 'effective_session')):
            return recovery
        for field in ('prepare_at', 'execution_open_at', 'execute_at', 'execution_close_at'):
            stamp = datetime.fromisoformat(marker[field])
            if not _aware(cycle.get(field)) or cycle[field] != stamp:
                return recovery
        deadline = recovery.deadline
        for field in ('publisher_deadline_at', 'worker_deadline_at'):
            bound = marker[field]
            if bound is not None:
                deadline = min(deadline, datetime.fromisoformat(bound)-timedelta(microseconds=1))
        return replace(recovery, phase=('AUTOMATION_SHADOW_ATTESTATION'
            if marker['worker_deadline_at'] is not None else 'AUTOMATION_CLOSING_DATA'),
            deadline=deadline)
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return recovery


def _availability_attempt(cycle: Mapping) -> int | None:
    if (cycle.get('callback_failure') not in ('SOURCE_DATA_PENDING', 'TRANSIENT_INFRASTRUCTURE')
            or cycle.get('terminal_reason') is not None):
        return None
    exception_type = cycle.get('exception_type')
    if (not isinstance(exception_type, str) or len(exception_type) > 512
            or _EXCEPTION_TYPE.fullmatch(exception_type) is None):
        return None
    attempt = cycle.get('phase_attempt_count')
    if type(attempt) is not int or attempt < 1:
        return None
    # The SQL reader normally normalizes naive legacy clocks. Its marker keeps
    # those values from acquiring this stricter availability-only allowance.
    if ('availability_retry_clocks_aware' in cycle
            and cycle['availability_retry_clocks_aware'] is not True):
        return None
    return attempt


def _retry_session_window(cycle: Mapping) -> tuple[datetime, datetime] | None:
    try:
        from sentinel.feed import calendar

        decision, effective = cycle.get('decision_session'), cycle.get('effective_session')
        if (not isinstance(decision, str) or not isinstance(effective, str)
                or date.fromisoformat(decision).isoformat() != decision
                or date.fromisoformat(effective).isoformat() != effective
                or calendar.session_on_or_after(decision) != decision
                or calendar.next_session(decision) != effective):
            return None
        return calendar.session_window(effective)
    except (ValueError, TypeError, OverflowError, RuntimeError):
        return None


def availability_recovery(cycle: Mapping | None) -> RecoveryEvidence | None:
    """Keep this retry amber only until its original actual next-session open."""
    if not isinstance(cycle, Mapping) or cycle.get('state') != 'RETRY_WAIT':
        return None
    phase = cycle.get('retry_phase')
    if (phase not in ('REFRESH', 'PREPARE')
            or cycle.get('availability_retry_unbounded') is not True):
        return None
    attempt = _availability_attempt(cycle)
    wake, saved_open = cycle.get('next_wake_at'), cycle.get('execution_open_at')
    if attempt is None or not _aware(wake) or not _aware(saved_open) or wake >= saved_open:
        return None
    window = _retry_session_window(cycle)
    if window is None or saved_open != window[0]:
        return None
    recovery = RecoveryEvidence(
        phase=f'AUTOMATION_{phase}_AVAILABILITY', automatic=True,
        attempt=attempt, next_attempt_at=wake,
        deadline=saved_open - timedelta(microseconds=1))
    return _closing_data_recovery(cycle, recovery)


def _native_cash_amount_retry(cycle: Mapping) -> RecoveryEvidence:
    """Name the qualified source wait without changing its scheduler bounds."""
    refused = RecoveryEvidence(phase='NATIVE_CASH_AMOUNT', automatic=False, operator_required=True)
    kind = NativeCashAmountWait
    phase = cycle.get('retry_phase')
    callback = cycle.get('observation_callback')
    native_pending = (cycle.get('failure_code') == kind.__name__
                      and cycle.get('failure_detail') == 'CASH_AMOUNT_PENDING')
    callback_running = (callback is not None and cycle.get('failure_code') is None
                        and cycle.get('failure_detail') is None)
    stamps = tuple(cycle.get(key) for key in (
        'prepare_at', 'updated_at', 'next_wake_at', 'execution_open_at', 'execution_close_at'))
    attempt = _availability_attempt(cycle)
    if (cycle.get('state') != 'RETRY_WAIT' or phase not in {'PREFLIGHT_RECOVER', 'PREPARE'}
            or not (callback_running if callback is not None else native_pending)
            or cycle.get('exception_type') != f'{kind.__module__}.{kind.__qualname__}'
            or cycle.get('availability_retry_unbounded') is not True
            or cycle.get('plan_id') is not None or attempt is None
            or not all(_aware(stamp) for stamp in stamps)):
        return refused
    prepared, updated, wake, opened, closed = stamps
    if callback is not None:
        try:
            failed = cycle.get('latest_failure_at') or cycle.get('diagnostic', {}).get('latest_failure_at')
            failed = datetime.fromisoformat(failed) if isinstance(failed, str) else failed
            started, deadline = callback['started_at'], callback['deadline']
        except (AttributeError, KeyError, TypeError, ValueError):
            return refused
        if (phase != 'PREFLIGHT_RECOVER' or not all(_aware(stamp) for stamp in (failed, started, deadline))
                or not prepared <= failed < wake <= started < deadline
                or not failed <= updated <= started < opened
                or _retry_session_window(cycle) != (opened, closed)):
            return refused
        return RecoveryEvidence(phase='AUTOMATION_PREFLIGHT_RECOVER_AVAILABILITY', automatic=True,
            attempt=attempt, next_attempt_at=wake,
            deadline=min(deadline, opened-timedelta(microseconds=1)))
    if (not prepared <= updated < wake < opened
            or _retry_session_window(cycle) != (opened, closed)):
        return refused
    return RecoveryEvidence(phase='NATIVE_CASH_AMOUNT', automatic=True, attempt=attempt,
        next_attempt_at=wake, deadline=opened-timedelta(microseconds=1))


def _planless_preflight_retry(cycle: Mapping) -> RecoveryEvidence | None:
    """Use the original scheduled retry or its matching owned callback."""
    kind = PreflightPublicationPinUnavailable
    if (cycle.get('retry_phase') != 'PREFLIGHT_RECOVER'
            or cycle.get('availability_retry_unbounded') is not True
            or cycle.get('callback_failure') != 'TRANSIENT_INFRASTRUCTURE'
            or cycle.get('plan_id') is not None
            or cycle.get('failure_code') != kind.__name__
            or cycle.get('exception_type') != f'{kind.__module__}.{kind.__qualname__}'):
        return None
    attempt = _availability_attempt(cycle)
    prepared, updated, wake, opened = (cycle.get(key) for key in (
        'prepare_at', 'updated_at', 'next_wake_at', 'execution_open_at'))
    if (attempt is None or not all(_aware(stamp) for stamp in (prepared, updated, wake, opened))
            or not prepared <= updated < wake < opened):
        return None
    window = _retry_session_window(cycle)
    if window is None or opened != window[0]:
        return None
    callback = cycle.get('observation_callback')
    if isinstance(callback, Mapping):
        started, deadline = callback.get('started_at'), callback.get('deadline')
        if not _aware(started) or not _aware(deadline) or not wake <= started < deadline:
            return None
        boundary = min(deadline, opened - timedelta(microseconds=1))
    else:
        boundary = wake
    recovery = RecoveryEvidence(phase='AUTOMATION_PREFLIGHT_RECOVER_AVAILABILITY',
        automatic=True, attempt=attempt, next_attempt_at=wake, deadline=boundary)
    # Publisher contention bounds this preflight; it does not turn recovery
    # into REFRESH or bypass the broker's matching preflight witness.
    return replace(_closing_data_recovery(cycle, recovery), phase=recovery.phase)


def _reconciliation_retry(cycle: Mapping) -> RecoveryEvidence | None:
    """A retry of the original plan remains pending through its session close."""
    plan = cycle.get('plan_id')
    if (cycle.get('retry_phase') != 'RECOVER'
            or cycle.get('availability_retry_unbounded') is not True
            or not isinstance(plan, str) or not plan):
        return None
    attempt = _availability_attempt(cycle)
    opened, execute, updated, wake, closed = (cycle.get(key) for key in (
        'execution_open_at', 'execute_at', 'updated_at', 'next_wake_at', 'execution_close_at'))
    if (attempt is None or not all(_aware(value) for value in (opened, execute, updated, wake, closed))
            or not opened <= execute <= updated < wake < closed):
        return None
    if _retry_session_window(cycle) != (opened, closed):
        return None
    return RecoveryEvidence(phase='AUTOMATION_RECOVER_AVAILABILITY', automatic=True,
        attempt=attempt, next_attempt_at=wake, deadline=closed-timedelta(microseconds=1))


def execution_entry_backup_retry(cycle: Mapping) -> RecoveryEvidence | None:
    """The live scheduler proved this exact fenced transport never started."""
    kind = ExecutionEntryBackupBusy
    diagnostic = cycle.get('diagnostic')
    if (cycle.get('state') != 'RETRY_WAIT' or cycle.get('retry_phase') != 'EXECUTE'
            or cycle.get('availability_retry_unbounded') is not True
            or cycle.get('callback_failure') != 'TRANSIENT_INFRASTRUCTURE'
            or cycle.get('failure_code') != kind.__name__
            or cycle.get('exception_type') != f'{kind.__module__}.{kind.__qualname__}'
            or not cycle.get('plan_id') or not isinstance(diagnostic, Mapping)
            or diagnostic.get('execution_entry_transport_unstarted') is not True
            or diagnostic.get('backup_busy_reason') not in tuple(reason.value for reason in BackupProofBusyReason)
            or diagnostic.get('original_execution_deadline_at') != cycle.get('original_execution_deadline_at')):
        return None
    attempt = _availability_attempt(cycle)
    opened, execute, updated, wake, closed = (cycle.get(key) for key in (
        'execution_open_at', 'execute_at', 'updated_at', 'next_wake_at', 'execution_close_at'))
    deadline = clean_execution_deadline(cycle)
    if (attempt is None or deadline is None
            or not all(_aware(stamp) for stamp in (opened, execute, updated, wake, closed))
            or not opened <= execute <= updated < wake < deadline
            or _retry_session_window(cycle) != (opened, closed)):
        return None
    return RecoveryEvidence(phase='AUTOMATION_EXECUTE_ENTRY_AVAILABILITY',
        automatic=True, attempt=attempt, next_attempt_at=wake,
        deadline=deadline-timedelta(microseconds=1))


def _native_fee_posting_retry(cycle: Mapping, diagnostic: Mapping) -> RecoveryEvidence:
    """Use the scheduler's original phase cutoff, including after a restart."""
    refused = RecoveryEvidence(phase='NATIVE_FEE_POSTING', automatic=False, operator_required=True)
    kind = NativeFeePostingWait
    phase = cycle.get('retry_phase')
    window = _retry_session_window(cycle)
    opened, execute, updated, wake, closed = (cycle.get(key) for key in (
        'execution_open_at', 'execute_at', 'updated_at', 'next_wake_at', 'execution_close_at'))
    if (cycle.get('state') != 'RETRY_WAIT' or phase not in {'PREFLIGHT_RECOVER', 'PREPARE', 'RECOVER'}
            or cycle.get('failure_code') != kind.__name__
            or cycle.get('exception_type') != f'{kind.__module__}.{kind.__qualname__}'
            or cycle.get('callback_failure') != 'NATIVE_FEE_POSTING_PENDING'
            or cycle.get('terminal_reason') is not None
            or cycle.get('availability_retry_clocks_aware') is False
            or not all(_aware(stamp) for stamp in (opened, execute, updated, wake, closed))
            or window != (opened, closed)):
        return refused
    attempt = cycle.get('phase_attempt_count')
    if type(attempt) is not int or attempt < 1:
        return refused
    try:
        deadline = datetime.fromisoformat(diagnostic['native_fee_posting_deadline_at'])
    except (KeyError, TypeError, ValueError):
        return refused
    if not _aware(deadline) or not updated < wake <= deadline:
        return refused
    if phase in {'PREFLIGHT_RECOVER', 'PREPARE'}:
        if deadline != opened or cycle.get('plan_id') is not None:
            return refused
    elif not cycle.get('plan_id') or not opened <= execute <= updated < deadline <= closed:
        return refused
    return RecoveryEvidence(phase='NATIVE_FEE_POSTING', automatic=True, attempt=attempt,
        next_attempt_at=wake, deadline=deadline-timedelta(microseconds=1))


def availability_label(cycle: Mapping, recovery: RecoveryEvidence) -> str:
    if (recovery.phase == 'AUTOMATION_PREFLIGHT_RECOVER_AVAILABILITY'
            and cycle.get('exception_type') == f'{NativeCashAmountWait.__module__}.{NativeCashAmountWait.__qualname__}'):
        state = 'CHECKING PAPER ACCOUNT · ALPACA CASH AMOUNT PENDING · AFFECTED TRADING BLOCKED'
    elif recovery.phase == 'NATIVE_CASH_AMOUNT':
        state = 'WAITING FOR ALPACA CASH AMOUNT · AFFECTED TRADING BLOCKED'
    elif recovery.phase == 'NATIVE_FEE_POSTING':
        state = 'WAITING FOR FEE TO POST'
    elif recovery.phase == 'AUTOMATION_PREFLIGHT_RECOVER_AVAILABILITY':
        state = 'WAITING TO READ PUBLISHED MARKET DATA'
    elif recovery.phase == 'AUTOMATION_RECOVER_AVAILABILITY':
        state = 'RETRYING RECONCILIATION'
    elif recovery.phase == 'AUTOMATION_EXECUTE_ENTRY_AVAILABILITY':
        state = 'WAITING FOR BACKUP PROOF'
    else:
        state = ('WAITING FOR INPUTS' if cycle.get('callback_failure') == 'SOURCE_DATA_PENDING'
                 else 'RETRYING AVAILABILITY')
    return f'{state} · ATTEMPT {recovery.attempt}'


def availability_refusal(
        cycle: Mapping, accepted: RecoveryEvidence | None) -> RecoveryEvidence | None:
    """A malformed explicit request cannot regain a generic retry allowance."""
    if (accepted is None and cycle.get('state') == 'RETRY_WAIT'
            and cycle.get('availability_retry_unbounded') is True):
        return RecoveryEvidence(
            phase=f"AUTOMATION_{str(cycle.get('retry_phase') or 'UNKNOWN').upper()}_AVAILABILITY_REFUSED",
            automatic=False, operator_required=True)
    return None


def protected_day_wait(value, effective_session=None, plan_id=None):
    """Parse original positive evidence without granting a new lifetime."""
    try:
        wait = ProtectedDayWait.model_validate(value)
        return wait if (effective_session is None or str(wait.effective_session) == str(effective_session)) and (plan_id is None or wait.plan_id == plan_id) else None
    except (ValueError, TypeError, ArithmeticError):
        return None


def clean_execution_deadline(cycle):
    """Read the producer's original cutoff; a market close cannot extend it."""
    try:
        def aware(value):
            result = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
            if not _aware(result):
                raise ValueError("execution timing must be timezone aware")
            return result
        deadline = aware(cycle.get("original_execution_deadline_at"))
        opened = aware(cycle.get("execution_open_at"))
        execute = aware(cycle.get("execute_at"))
        closed = aware(cycle.get("execution_close_at"))
        return deadline if opened <= execute <= deadline <= min(closed, opened + timedelta(seconds=600)) else None
    except (ValueError, TypeError, ArithmeticError):
        return None


def verified_posting_wait(execution):
    from sentinel.execution.fractional_progress import PostingFunds
    try:
        return PostingFunds.from_dict(execution.get('posting_funds')).credit_can_fund_order()
    except (TypeError, ValueError, ArithmeticError):
        return False


def submitted_commands_progress(cycle: Mapping, *, cash_wait: bool = False) -> bool:
    """Validate the clean execution attempt and its reported action."""
    if (cycle.get('state') != 'RECONCILING'
            or cycle.get('failure_code') != ('CASH_POSTING_WAIT' if cash_wait else 'COMMANDS_IN_FLIGHT')
            or any(cycle.get(k) for k in ('terminal_reason', 'callback_failure', 'exception_type'))):
        return False
    diagnostic = cycle.get('diagnostic')
    if (not isinstance(diagnostic, Mapping)
            or diagnostic.get('paper_submission_authorized') is not True
            or diagnostic.get('operator_attention_required') is not False):
        return False
    plan, execution = diagnostic.get('plan'), diagnostic.get('execution')
    if (not isinstance(plan, Mapping) or not cycle.get('plan_id')
            or plan.get('plan_id') != cycle['plan_id']
            or not isinstance(execution, Mapping) or execution.get('runtime_state') != 'RUNNING'
            or execution.get('refused') != {}
            or execution.get('restricted_securities') != {}):
        return False
    deferred = execution.get('deferred')
    settlement = execution.get('settlement_deferred', [])
    posting = execution.get('posting_deferred', [])
    if cash_wait and (not posting or settlement != []):
        return False
    if deferred != [] or settlement != [] or posting != []:
        if (not isinstance(deferred, list) or not 0 < len(deferred) <= 100
                or any(not isinstance(sid, str) or not sid for sid in deferred)
                or len(set(deferred)) != len(deferred)
                or not isinstance(settlement, list) or not isinstance(posting, list)
                or deferred != settlement + posting
                or (posting and not verified_posting_wait(execution))
                or execution.get('deferral_reasons') != {}):
            return False
    submitted = execution.get('submitted')
    if (not isinstance(submitted, list) or len(submitted) > 100 or bool(submitted) == cash_wait
            or any(not isinstance(key, str) or not 0 < len(key) <= 200 for key in submitted)
            or len(set(submitted)) != len(submitted)):
        return False
    for proof in (diagnostic.get('preflight'), execution.get('reconciliation')):
        if (not isinstance(proof, Mapping) or proof.get('clean') is not True
                or proof.get('runtime_state') != 'RUNNING'
                or proof.get('unresolved') != [] or proof.get('foreign_orders') != []
                or proof.get('foreign_positions') != [] or proof.get('restricted_securities') != {}
                or type(proof.get('observation_id')) not in (int, str)
                or re.fullmatch(r'[1-9][0-9]{0,19}', str(proof['observation_id'])) is None):
            return False
    if str(execution['reconciliation']['observation_id']) != cycle.get('clean_reconciliation_id'):
        return False
    clocks = [cycle.get(k) for k in ('execution_open_at', 'execute_at', 'updated_at',
                                    'next_wake_at', 'execution_close_at')]
    if not all(_aware(value) for value in clocks):
        return False
    opened, execute, updated, wake, closed = clocks
    return opened <= execute <= updated < wake <= closed


def posting_wait_deadline(cycle: Mapping) -> datetime | None:
    if not submitted_commands_progress(cycle, cash_wait=True):
        return None
    deadline = clean_execution_deadline(cycle)
    diagnostic_deadline = clean_execution_deadline(dict(
        cycle, original_execution_deadline_at=cycle['diagnostic'].get('original_execution_deadline_at')))
    if deadline is None or deadline != diagnostic_deadline or cycle['next_wake_at'] >= deadline:
        return None
    return deadline - timedelta(microseconds=1)


@dataclass(frozen=True)
class CycleRecovery:
    """One display interpretation of durable retry facts, never authority."""

    evidence: RecoveryEvidence | None = None
    availability: RecoveryEvidence | None = None
    availability_refused: bool = False
    protected_wait: ProtectedDayWait | None = None
    protected_recovery: RecoveryEvidence | None = None
    clean_execution_wait: bool = False


def _working_order_recovery(cycle, diagnostic):
    """Bound the cycle's own clean working-order observation and its next action."""
    from sentinel.execution.market_reservation_record import current_working_receipt

    updated = cycle.get('updated_at')
    wake = cycle.get('next_wake_at')
    opened, closed = cycle.get('execute_at'), cycle.get('execution_close_at')
    if (not all(_aware(stamp) for stamp in (opened, updated, wake, closed))
            or not opened <= updated <= wake <= closed
            or not cycle.get('plan_id')
            or cycle.get('retry_phase') != 'RECOVER' or diagnostic.get('retry_phase') != 'RECOVER'
            or any(cycle.get(key) for key in ('failure_code', 'failure_detail', 'terminal_reason',
                                              'exception_type', 'callback_failure'))
            or diagnostic.get('runtime_state') != 'RUNNING'
            or any(diagnostic.get(k) != [] for k in ('unresolved', 'foreign_orders', 'foreign_positions'))
            or not current_working_receipt(diagnostic, plan_id=cycle.get('plan_id'),
                observation_id=cycle.get('clean_reconciliation_id'), now=updated)):
        return None
    # A poll becoming due does not expire the producer's clean 60-second
    # observation. Callback registration can follow that wake after startup.
    end = closed
    callback = cycle.get('observation_callback')
    if callback is not None:
        if not isinstance(callback, Mapping):
            return None
        start, end = callback.get('started_at'), callback.get('deadline')
        if not (_aware(start) and _aware(end) and wake <= start < end):
            return None
    observed = datetime.fromisoformat(diagnostic['observed_at'])
    return RecoveryEvidence(phase='WORKING_ORDER_RECONCILIATION', automatic=True,
        next_attempt_at=wake,
        deadline=min(end, closed, observed + timedelta(seconds=60)))


def project_cycle_recovery(
        cycle: Mapping | None, *, phases: tuple[str, ...] | None = None,
        failure_domains: tuple[str, ...] | None = None,
        allow_legacy_attempt: bool = False) -> CycleRecovery:
    """Apply typed refusal before any fallback, retaining caller read scopes.

    A source reader may narrow phase/domain and requires a phase attempt count.
    The historical summary/step views explicitly permit their old total-count
    fallback. Neither policy can renew a producer deadline.
    """
    if not isinstance(cycle, Mapping):
        return CycleRecovery()
    diagnostic = cycle.get('diagnostic')
    diagnostic = diagnostic if isinstance(diagnostic, Mapping) else {}
    phase = str(cycle.get('retry_phase') or diagnostic.get('retry_phase') or '').upper()
    if ((phases is not None and phase not in phases)
            or (failure_domains is not None
                and str(cycle.get('failure_domain') or '').upper() not in failure_domains)):
        return CycleRecovery()
    failed = bool(cycle.get('failure_code') or cycle.get('failure_detail'))
    wait = (protected_day_wait(cycle.get('protected_day_wait'),
                              cycle.get('effective_session'), cycle.get('plan_id'))
            if failure_domains is None and not failed else None)
    if wait is not None and (wait.plan_id != cycle.get('plan_id')
                             or str(wait.effective_session) != str(cycle.get('effective_session'))):
        wait = None
    wait_recovery = (RecoveryEvidence(
        phase='PROTECTED_DAY_ORDER_OBSERVATION', automatic=True,
        next_attempt_at=cycle.get('next_wake_at'),
        deadline=min(wait.deadline, wait.observed_at + timedelta(minutes=10)))
        if wait is not None else None)
    if str(cycle.get('state') or '').upper() != 'RETRY_WAIT':
        return CycleRecovery(protected_wait=wait, protected_recovery=wait_recovery)
    if (cycle.get('failure_code') == NativeCashAmountWait.__name__
            or cycle.get('exception_type') == f'{NativeCashAmountWait.__module__}.{NativeCashAmountWait.__qualname__}'):
        cash = _native_cash_amount_retry(cycle)
        return CycleRecovery(evidence=cash, availability=cash if cash.automatic else None,
                             availability_refused=not cash.automatic)
    if (cycle.get('failure_code') == NativeFeePostingWait.__name__
            or cycle.get('callback_failure') == 'NATIVE_FEE_POSTING_PENDING'
            or 'native_fee_posting_deadline_at' in diagnostic):
        fee = _native_fee_posting_retry(cycle, diagnostic)
        return CycleRecovery(evidence=fee, availability=fee if fee.automatic else None,
                             availability_refused=not fee.automatic)
    availability = (availability_recovery(cycle) or _planless_preflight_retry(cycle)
                    or _reconciliation_retry(cycle) or execution_entry_backup_retry(cycle))
    refused = availability_refusal(cycle, availability)
    if refused is not None:
        return CycleRecovery(evidence=refused, availability_refused=True)
    if availability is not None:
        return CycleRecovery(evidence=availability, availability=availability)
    if wait is not None:
        return CycleRecovery(evidence=wait_recovery, protected_wait=wait,
                             protected_recovery=wait_recovery)
    working = _working_order_recovery(cycle, diagnostic) if phases is None and failure_domains is None else None
    if working is not None:
        return CycleRecovery(evidence=working)
    clean = (failure_domains is None and phase == 'EXECUTE' and not failed
             and cycle.get('phase_max_attempts') is None)
    if clean:
        return CycleRecovery(evidence=RecoveryEvidence(
            phase='CLEAN_RECOVERY_EXECUTION_WAKE', automatic=True,
            next_attempt_at=cycle.get('next_wake_at'),
            deadline=clean_execution_deadline(cycle)), clean_execution_wait=True)
    attempt = cycle.get('phase_attempt_count')
    if attempt is None and allow_legacy_attempt:
        attempt = cycle.get('attempt_count')
    return CycleRecovery(evidence=RecoveryEvidence(
        phase=f'AUTOMATION_{phase or "RECOVERY"}', automatic=True,
        attempt=attempt, maximum_attempts=cycle.get('phase_max_attempts'),
        next_attempt_at=cycle.get('next_wake_at'),
        operator_required=bool(cycle.get('terminal_reason'))))
