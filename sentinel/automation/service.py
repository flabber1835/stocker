"""Restart-convergent Stage 4 orchestration around injected canonical paths.

This module cannot construct a broker and imports neither migration nor paper
administration.  Its callbacks are supplied by the separately guarded runtime.
"""
from __future__ import annotations

from contextlib import closing

import asyncio
import ctypes
import hashlib
import inspect
import json
import logging
import math
import multiprocessing
import os
import signal
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Awaitable, Callable, Mapping, TypeAlias

from pydantic import ValidationError

from sentinel import opening_stage_log
from sentinel.authority.verdict_timing import renewal_age
from sentinel.automation import integrity, parked_wait, schedule, store
from sentinel.automation.source_completion import SourceCompletionHint, progressed
from sentinel.backup_guard import BUSY_RETRY_MAX_SECONDS
from sentinel.execution.identity import ALPACA_LIVE_BROKER, ALPACA_PAPER_BROKER, DeploymentIdentity
from sentinel.execution.journal import WriterLockUnavailable, in_flight_commands
from sentinel.automation.model import (
    AutomationConfig,
    AutomationRefused,
    BackupProofBusy,
    CallbackDeadlineExceeded,
    ClosingDataPending,
    CorporateActionPending,
    CycleContext,
    CycleRecord,
    CycleSpec,
    CycleState,
    DataIntegrityFailure,
    ExecutionEntryBackupBusy,
    ExecuteDisposition,
    ExecuteResult,
    HumanInterventionRequired,
    LeaderPermit,
    NativeFeePostingWait,
    NonRetryableCallbackRefused,
    PermanentOperationalRefusal,
    protected_day_wait,
    PrepareResult,
    ProspectiveReplacementRefused,
    PreflightPublicationPinUnavailable,
    RefreshPublicationPinUnavailable,
    RefreshResult,
    reduction_continuation_observation,
    SoftwareDefect,
    SourceDataPending,
    SupervisorIntegrityFailure,
    TickAction,
    TickResult,
    StaleLeaderRefused,
    TransientInfrastructureFailure,
)


CALLBACK_AUTHORITY_SECONDS = 60
_RESTARTABLE_DEADLINE_PHASES = frozenset({
    "REFRESH", "PREFLIGHT_RECOVER", "PREPARE", "RECOVER",
})


def _timed_terminal_transition(path: str, operation: Callable[[], CycleRecord]) -> CycleRecord:
    """Measure the fenced terminal write, commit and reload as one operation."""
    if path not in {"EXECUTE", "RECOVER"}:
        raise ValueError("unknown terminal transition path")
    started_ns = time.perf_counter_ns()
    returned = False
    try:
        cycle = operation()
        returned = True
        return cycle
    finally:
        elapsed_ms = min(
            max(0, (time.perf_counter_ns() - started_ns) // 1_000_000),
            86_400_000)
        opening_stage_log.info(
            "automation_execution_stage stage=terminal_transition_and_commit "
            "path=%s returned=%s elapsed_ms=%d",
            path, returned, elapsed_ms)


PrepareCallable: TypeAlias = Callable[
    [CycleContext], PrepareResult | Mapping[str, Any]
    | Awaitable[PrepareResult | Mapping[str, Any]]]
ExecuteCallable: TypeAlias = Callable[
    [CycleContext], ExecuteResult | Mapping[str, Any]
    | Awaitable[ExecuteResult | Mapping[str, Any]]]
RefreshCallable: TypeAlias = Callable[
    [CycleContext], RefreshResult | Mapping[str, Any]
    | Awaitable[RefreshResult | Mapping[str, Any]]]
RecoverCallable: TypeAlias = Callable[
    [CycleContext], ExecuteResult | Mapping[str, Any]
    | Awaitable[ExecuteResult | Mapping[str, Any]]]
NotifyCallable: TypeAlias = Callable[
    [Any, TickResult | BaseException], Any | Awaitable[Any]]
TerminalCallable: TypeAlias = Callable[
    [Any, TickResult], Any | Awaitable[Any]]
SourceCompletionCallable: TypeAlias = Callable[
    [CycleRecord], SourceCompletionHint | None]


async def _resolve(value):
    if inspect.isawaitable(value):
        return await value
    return value


@dataclass(frozen=True)
class PhasePolicy:
    """Data-owned retry and terminal policy for one callback phase."""

    callback_attribute: str
    success_state: CycleState
    max_attempts_field: str
    retry_state: CycleState = CycleState.RETRY_WAIT
    terminal_state: CycleState = CycleState.BLOCKED


@dataclass(frozen=True)
class _CallbackOutcome:
    """Keep BaseException delivery on the service caller task.

    asyncio treats SystemExit and KeyboardInterrupt raised by a child task as
    loop-level termination signals.  Crash-injection callbacks deliberately
    use those exceptions, so capture them in the child and re-raise them from
    the service task after the deadline race has selected the callback.
    """

    value: Any = None
    error: BaseException | None = None


_CHILD_EXCEPTION_TYPES = {
    (cls.__module__, cls.__qualname__): cls for cls in (
        BackupProofBusy,
        ExecutionEntryBackupBusy,
        CallbackDeadlineExceeded,
        ClosingDataPending,
        DataIntegrityFailure,
        HumanInterventionRequired,
        NativeFeePostingWait,
        NonRetryableCallbackRefused,
        PermanentOperationalRefusal,
        PreflightPublicationPinUnavailable,
        RefreshPublicationPinUnavailable,
        SoftwareDefect,
        SourceDataPending,
        StaleLeaderRefused,
        TransientInfrastructureFailure,
    )
}
_REVIEWED_FAILURE_DOMAINS = frozenset({"BACKUP"})
_PUBLICATION_PIN_EXCEPTION = (
    f"{RefreshPublicationPinUnavailable.__module__}.{RefreshPublicationPinUnavailable.__qualname__}")
_BACKUP_BUSY_EXCEPTION = f"{BackupProofBusy.__module__}.{BackupProofBusy.__qualname__}"
_EXECUTION_ENTRY_BACKUP_BUSY_EXCEPTION = (
    f"{ExecutionEntryBackupBusy.__module__}.{ExecutionEntryBackupBusy.__qualname__}")


def _failure_domain(exc: BaseException) -> str | None:
    """Return only a reviewed domain carried by a typed callback failure."""
    domain = str(getattr(exc, "failure_domain", "") or "").strip().upper()
    return domain if domain in _REVIEWED_FAILURE_DOMAINS else None


def _reviewed_child_exception_type(
        exc: BaseException) -> type[BaseException] | None:
    """Select the most-specific reviewed class represented by ``exc``."""
    actual = type(exc)
    exact = _CHILD_EXCEPTION_TYPES.get(
        (actual.__module__, actual.__qualname__))
    if exact is actual:
        return exact
    matches = tuple(
        candidate for candidate in _CHILD_EXCEPTION_TYPES.values()
        if candidate not in (BackupProofBusy, ExecutionEntryBackupBusy, ClosingDataPending, PreflightPublicationPinUnavailable,
                             RefreshPublicationPinUnavailable)
        and isinstance(exc, candidate))
    if not matches:
        return None
    mro = actual.__mro__
    return min(
        matches,
        key=lambda candidate: (
            mro.index(candidate),
            candidate.__module__,
            candidate.__qualname__))


def _json_default(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    raise TypeError(f"callback result contains {type(value).__name__}")


def _arm_parent_death_sigkill(expected_parent_pid: int) -> None:
    """Bind a Linux callback to the exact worker that constructed it."""
    if sys.platform != "linux":  # process groups remain the portable boundary
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
        error = ctypes.get_errno()
        raise OSError(error, "PR_SET_PDEATHSIG failed")
    if os.getppid() != expected_parent_pid:
        os.kill(os.getpid(), signal.SIGKILL)


def _callback_child(
        callback, context, channel, expected_parent_pid: int,
        process_group_ready, phase: str = "", deadline: float | None = None) -> None:
    """Execute one production callback in a disposable OS process."""
    try:
        os.setpgid(0, 0)
        process_group_ready.set()
        _arm_parent_death_sigkill(expected_parent_pid)
        with opening_stage_log.callback_startup(phase, "child_entry"):
            # ``fork`` inherits the parent's running-loop marker. The child owns no
            # parent tasks or descriptors and starts one fresh loop for its callback.
            asyncio.events._set_running_loop(None)                # noqa: SLF001
        async def run_callback():
            if deadline is None:
                return await callback(context)
            if asyncio.get_running_loop().time() >= deadline:
                raise CallbackDeadlineExceeded(f"{phase} callback startup exhausted its budget")
            budget = asyncio.timeout_at(deadline)
            try:
                async with budget:
                    return await callback(context)
            except TimeoutError as exc:
                if not budget.expired():
                    raise
                raise CallbackDeadlineExceeded(f"{phase} callback exceeded its original budget") from exc

        value = asyncio.run(run_callback())
        if hasattr(value, "model_dump"):
            value = value.model_dump(mode="json")
        payload = {
            "kind": "result",
            "value": value,
        }
    except BaseException as exc:                              # noqa: BLE001
        reviewed_class = _reviewed_child_exception_type(exc)
        serialized_class = reviewed_class or type(exc)
        payload = {
            "kind": "error",
            "name": serialized_class.__name__,
            "module": serialized_class.__module__,
            "qualname": serialized_class.__qualname__,
            "actual_module": type(exc).__module__,
            "actual_qualname": type(exc).__qualname__,
            "detail": str(exc),
            "reviewed": reviewed_class is not None,
            "failure_domain": _failure_domain(exc),
            "backup_busy_reason": exc.reason.value if isinstance(exc, BackupProofBusy) else None,
            "retry_after_seconds": getattr(exc, "retry_after_seconds", 0),
            "publisher_deadline_at": (exc.publisher_deadline_at
                if type(exc) in (ClosingDataPending, PreflightPublicationPinUnavailable) else None),
            "worker_deadline_at": (exc.worker_deadline_at
                if type(exc) is ClosingDataPending else None),
            "recheck_at": exc.recheck_at if type(exc) is ClosingDataPending else None,
        }
    try:
        channel.send_bytes(json.dumps(
            payload, sort_keys=True, separators=(",", ":"),
            default=_json_default).encode("utf-8"))
    except BaseException as exc:                              # noqa: BLE001
        fallback = {
            "kind": "error",
            "name": "SoftwareDefect",
            "module": SoftwareDefect.__module__,
            "qualname": SoftwareDefect.__qualname__,
            "actual_module": type(exc).__module__,
            "actual_qualname": type(exc).__qualname__,
            "detail": (
                "callback IPC serialization failed: "
                f"{type(exc).__name__}: {exc}"),
            "reviewed": True,
        }
        try:
            channel.send_bytes(json.dumps(fallback).encode("utf-8"))
        except BaseException:                                 # noqa: BLE001
            pass
    finally:
        channel.close()


def _decode_child_callback(payload: bytes):
    try:
        envelope = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SoftwareDefect(
            f"callback child returned malformed IPC evidence: {exc}") from exc
    if envelope.get("kind") == "result":
        return envelope.get("value")
    name = str(envelope.get("name", "SoftwareDefect"))
    module = str(envelope.get("module", "unknown"))
    qualname = str(envelope.get("qualname", name))
    detail = str(envelope.get("detail", "callback child failed"))
    if (module, qualname) == ("builtins", "SystemExit"):
        raise SystemExit(detail)
    if (module, qualname) == ("builtins", "KeyboardInterrupt"):
        raise KeyboardInterrupt(detail)
    trusted = _CHILD_EXCEPTION_TYPES.get((module, qualname))
    if bool(envelope.get("reviewed")) and trusted is not None:
        if trusted in (ClosingDataPending, PreflightPublicationPinUnavailable):
            deadlines = {}
            fields = (('publisher_deadline_at', 'worker_deadline_at', 'recheck_at')
                      if trusted is ClosingDataPending else ('publisher_deadline_at',))
            for field in fields:
                raw_deadline = envelope.get(field)
                try:
                    if raw_deadline is not None and not isinstance(raw_deadline, str):
                        raise ValueError('deadline is not an ISO clock')
                    value = datetime.fromisoformat(raw_deadline) if raw_deadline is not None else None
                    if value is not None and value.utcoffset() is None:
                        raise ValueError('deadline is not aware')
                    deadlines[field] = value
                except (TypeError, ValueError) as exc:
                    name = field.removesuffix('_at').replace('_', ' ')
                    raise SoftwareDefect(f'callback child returned an invalid {name}') from exc
            decoded = trusted(detail, **deadlines)
        elif trusted in (BackupProofBusy, ExecutionEntryBackupBusy):
            if trusted is ExecutionEntryBackupBusy and (
                    envelope.get("actual_module"), envelope.get("actual_qualname")) != (module, qualname):
                raise SoftwareDefect("callback child returned an inexact execution entry refusal")
            try:
                decoded = trusted(detail, reason=envelope.get("backup_busy_reason"))
            except (TypeError, ValueError) as exc:
                raise SoftwareDefect("callback child returned an invalid backup busy reason") from exc
        else:
            decoded = trusted(detail)
        if isinstance(decoded, TransientInfrastructureFailure):
            delay = envelope.get("retry_after_seconds", 0)
            if type(delay) not in (int, float) or not math.isfinite(delay) or delay < 0:
                raise SoftwareDefect("callback child returned an invalid retry delay")
            decoded.retry_after_seconds = delay
        failure_domain = str(
            envelope.get("failure_domain") or "").strip().upper()
        if failure_domain in _REVIEWED_FAILURE_DOMAINS:
            decoded.failure_domain = failure_domain
        raise decoded
    actual_module = str(envelope.get("actual_module", module))
    actual_qualname = str(envelope.get("actual_qualname", qualname))
    raise SoftwareDefect(
        f"unreviewed callback exception "
        f"{actual_module}.{actual_qualname}: {detail}")


async def _receive_callback_packet(channel) -> bytes:
    """Read one multiprocessing byte frame without blocking the scheduler."""
    stream = asyncio.StreamReader()
    pipe = os.fdopen(os.dup(channel.fileno()), "rb", buffering=0)
    try:
        transport, _ = await asyncio.get_running_loop().connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(stream), pipe)
        try:
            # Connection.send_bytes prefixes a signed network-order length.
            size = int.from_bytes(await stream.readexactly(4), "big", signed=True)
            if not 0 < size <= 16 * 1024 * 1024:
                raise SoftwareDefect("callback result exceeds the IPC frame bound")
            return await stream.readexactly(size)
        finally:
            transport.close()
    except asyncio.IncompleteReadError as exc:
        raise SoftwareDefect("callback child exited without canonical result") from exc
    finally:
        pipe.close()


def _kill_callback_process(process, *, join_seconds: float = 1.0) -> None:
    """Kill the callback's complete process group, including orphaned children."""
    if process is None:
        return
    pid = process.pid
    if pid is None:
        # Process.start() can fail before any OS process exists. There is
        # nothing to signal or join; the caller still closes its IPC channels.
        return
    ready = getattr(process, "_sentinel_process_group_ready", None)
    try:
        if ready is not None and ready.is_set():
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        elif process.is_alive():
            process.kill()
    except AssertionError:  # constructed but never successfully started
        return
    process.join(timeout=join_seconds)
    deadline = time.monotonic() + join_seconds
    while (ready is not None and ready.is_set()
           and time.monotonic() < deadline):
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.01)
    if process.is_alive():
        raise SoftwareDefect("callback child could not be killed")


PHASE_POLICIES = {
    "REFRESH": PhasePolicy(
        "refresh", CycleState.PREPARING, "refresh_max_attempts"),
    "PREFLIGHT_RECOVER": PhasePolicy(
        "recover", CycleState.REFRESHING_DATA,
        "preflight_recover_max_attempts"),
    "PREPARE": PhasePolicy(
        "prepare", CycleState.PLAN_READY, "prepare_max_attempts"),
    "EXECUTE": PhasePolicy(
        "execute", CycleState.RECONCILING, "execute_max_attempts"),
    "RECOVER": PhasePolicy(
        "recover", CycleState.SUCCEEDED, "recover_max_attempts"),
}


def _consume_background_result(task: asyncio.Task) -> None:
    """Observe a late task exception without waiting for cancellation denial."""
    if task.cancelled():
        return
    try:
        task.exception()
    except BaseException:                                      # noqa: BLE001
        pass


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("automation tick clock must be timezone-aware")
    return value.astimezone(timezone.utc)


class AutomationService:
    """One deterministic tick; a process loop supplies wakeups and heartbeat."""

    _unattended_recovery = False

    def __init__(
            self, *, config: AutomationConfig, holder_id: str,
            refresh: RefreshCallable, prepare: PrepareCallable,
            recover: RecoverCallable, execute: ExecuteCallable,
            notify: NotifyCallable | None = None,
            terminal: TerminalCallable | None = None,
            source_completion_hint: SourceCompletionCallable | None = None,
            backup_proof_completed: Callable[[datetime], bool] | None = None,
            callback_authority: Callable | None = None,
            before_callback: Callable[[], None] | None = None,
            before_park: Callable[[], bool] | None = None) -> None:
        if not holder_id:
            raise ValueError("holder_id must be non-empty")
        self.config = config
        self.holder_id = holder_id
        self.refresh = refresh
        self.prepare = prepare
        self.recover = recover
        self.execute = execute
        self.notify = notify
        self.terminal = terminal
        self.source_completion_hint = source_completion_hint
        self.backup_proof_completed = backup_proof_completed
        self.callback_authority = callback_authority
        self.before_callback = before_callback
        self.before_park = before_park

    def _source_completion(self, cycle: CycleRecord) -> SourceCompletionHint | None:
        """An unavailable optional hint cannot change the existing retry."""
        probe = getattr(self, "source_completion_hint", None)
        if probe is None:
            return None
        try:
            value = probe(cycle)
            if value is None:
                return None
            hint = SourceCompletionHint.model_validate(value)
            return hint if hint.decision_session == cycle.decision_session else None
        except Exception:                                     # scheduling hint only
            return None

    def _advanced_source_completion(self, cycle: CycleRecord, *, now: datetime) -> SourceCompletionHint | None:
        diagnostic = cycle.diagnostic
        if diagnostic.get("retry_phase") != "REFRESH":
            return None
        if (diagnostic.get("callback_failure") != "SOURCE_DATA_PENDING"
                and not (diagnostic.get("callback_failure") == "TRANSIENT_INFRASTRUCTURE"
                         and diagnostic.get("exception_type") == _PUBLICATION_PIN_EXCEPTION
                         and cycle.failure_code == RefreshPublicationPinUnavailable.__name__
                         and cycle.plan_id is None
                         and cycle.prepare_at <= now < cycle.execution_open_at)):
            return None
        previous = diagnostic.get("source_completion_hint")
        if previous is None:
            return None
        current = self._source_completion(cycle)
        return current if progressed(previous, current,
                                     decision_session=cycle.decision_session) else None

    def _advanced_backup_proof(self, cycle: CycleRecord, *, now: datetime) -> bool:
        diagnostic = cycle.diagnostic
        if (self.backup_proof_completed is None
                or diagnostic.get("retry_phase") not in {"REFRESH", "PREPARE"}
                or diagnostic.get("exception_type") != _BACKUP_BUSY_EXCEPTION
                or cycle.failure_code != BackupProofBusy.__name__
                or not cycle.prepare_at <= now < cycle.execution_open_at):
            return False
        try:
            failed_at = datetime.fromisoformat(diagnostic["latest_failure_at"])
            return failed_at < now and self.backup_proof_completed(failed_at) is True
        except Exception:                                     # scheduling hint only
            return False

    def _schedule(self, now: datetime):
        """Production XNYS obligation; an isolated rehearsal may override it."""
        return schedule.for_clock(now, self.config)

    def _spec(self, control, obligation) -> CycleSpec:
        binding = control.binding
        if binding is None:
            raise AutomationRefused(
                "enabled automation control has incomplete identity")
        return CycleSpec(
            decision_session=obligation.decision_session,
            effective_session=obligation.effective_session,
            deployment_id=binding.deployment_id,
            broker=binding.broker,
            broker_account_id=binding.broker_account_id,
            takeover_epoch=binding.takeover_epoch,
            control_generation=control.generation,
            certificate_sha256=binding.certificate_sha256,
            rollout_mode=binding.rollout_mode,
            rollout_version=binding.rollout_version,
            config_sha256=binding.config_sha256,
            decision_close_at=obligation.decision_close_at,
            prepare_at=obligation.prepare_at,
            execution_open_at=obligation.execution_open_at,
            execute_at=obligation.execute_at,
            execution_close_at=obligation.execution_close_at,
        )

    def _retry_at(self, now: datetime, attempts: int) -> datetime:
        delay = min(
            self.config.retry_max_seconds,
            self.config.retry_base_seconds * (2 ** min(max(0, attempts - 1), int(self.config.retry_max_seconds).bit_length())))
        return now + timedelta(seconds=delay)

    @staticmethod
    def _completed_at(started_at: datetime, clock) -> datetime:
        """Use the caller's clock after awaited work; never reset an expiry."""
        completed = _utc(clock()) if clock is not None else started_at
        if completed < started_at:
            raise AutomationRefused("callback completion clock moved backwards")
        return completed

    def _latest_new_execution_at(self, cycle: CycleRecord) -> datetime:
        """Last instant where new transport preserves certified next-open intent.

        Maximum lateness is a distinct activation-fingerprinted policy field; it
        is not inferred from the intended execution delay or retry cadence.
        """
        window = self.config.debug_window_for(cycle)
        if window is not None:
            return window.not_after
        return min(
            cycle.execution_close_at,
            cycle.execute_at + timedelta(
                seconds=self.config.maximum_execution_lateness_seconds))

    def _opening_cutoffs(self, cycle: CycleRecord) -> dict[str, str] | None:
        """Record the original admission limits for the read-only dashboard."""
        if cycle.config_sha256 != self.config.fingerprint:
            return None
        window = self.config.debug_window_for(cycle)
        if self.config.paper_debug_window is not None and window is None:
            return None
        cutoff = self._latest_new_execution_at(cycle)
        buy_cutoff = (cutoff if window is not None else
                      min(cutoff, cycle.execution_open_at + timedelta(minutes=10)))
        return dict(new_orders=cutoff.isoformat(), buys=buy_cutoff.isoformat())

    def _execution_is_fresh(self, *, now: datetime, cycle: CycleRecord) -> bool:
        window = self.config.debug_window_for(cycle)
        if window is not None:
            return cycle.execute_at <= now < window.not_after
        return (
            cycle.execute_at <= now
            <= self._latest_new_execution_at(cycle)
            and now < cycle.execution_close_at
        )

    def _execution_expired(self, *, now: datetime, cycle: CycleRecord) -> bool:
        window = self.config.debug_window_for(cycle)
        if window is not None:
            return now >= window.not_after
        return (
            now > self._latest_new_execution_at(cycle)
            or now >= cycle.execution_close_at
        )

    def _reduction_window_open(self, *, now: datetime, cycle: CycleRecord) -> bool:
        return (cycle.broker in {"alpaca", "alpaca-live"} and cycle.plan_id is not None
                and self.config.debug_window_for(cycle) is None
                and cycle.execution_open_at <= now < cycle.execution_close_at)

    def _purchase_window_expired(self, *, now: datetime, cycle: CycleRecord) -> bool:
        return (self._execution_expired(now=now, cycle=cycle)
                or (self._reduction_window_open(now=now, cycle=cycle)
                    and now >= min(self._latest_new_execution_at(cycle),
                                   cycle.execution_open_at + timedelta(minutes=10))))

    def _transport_expired(self, *, now: datetime, cycle: CycleRecord) -> bool:
        return (self._purchase_window_expired(now=now, cycle=cycle)
                and not (reduction_continuation_observation(cycle) is not None
                         and self._reduction_window_open(now=now, cycle=cycle)))

    def _assert_clock_skew(
            self, *, now: datetime, conn_factory,
            clock: Callable[[], datetime] | None = None) -> datetime:
        """Bind host scheduling time to fresh PostgreSQL wall time."""
        from sentinel.dependency_availability import database_unavailable
        try:
            with closing(conn_factory()) as clock_conn:
                outer_start = time.monotonic()
                before = _utc(clock()) if clock is not None else now
                query_start = time.monotonic()
                database_now = _utc(integrity.database_now(clock_conn))
                query_end = time.monotonic()
        except Exception as exc:
            if database_unavailable(exc):
                raise TransientInfrastructureFailure(
                    'fresh database clock unavailable: ' + type(exc).__name__) from exc
            raise
        after = _utc(clock()) if clock is not None else now
        outer_end = time.monotonic()
        limit = float(self.config.maximum_clock_skew_seconds)
        readings = (outer_start, query_start, query_end, outer_end)
        inner = query_end - query_start
        outer = outer_end - outer_start
        wall_elapsed = (after - before).total_seconds()
        jump_lower = wall_elapsed - outer
        jump_upper = wall_elapsed - inner
        skew = max((before - database_now).total_seconds(),
                   (database_now - after).total_seconds(), 0.0)

        def refuse(message: str, *, reason: str, uncertain: bool = False) -> None:
            def finite(value: float) -> float | None:
                return value if math.isfinite(value) else None

            diagnostic = {
                'schema': 'sentinel.automation-clock-sample/1',
                'reason': reason,
                'classification': 'UNCERTAIN' if uncertain else 'REFUSED',
                'limit_seconds': limit,
                'host_before': before.isoformat(),
                'host_after': after.isoformat(),
                'database_now': database_now.isoformat(),
                'monotonic': [finite(value) for value in readings],
                'inner_seconds': finite(inner),
                'outer_seconds': finite(outer),
                'wall_seconds': wall_elapsed,
                'jump_lower_seconds': finite(jump_lower),
                'jump_upper_seconds': finite(jump_upper),
                'proven_skew_seconds': skew,
            }
            encoded = json.dumps(diagnostic, sort_keys=True, allow_nan=False,
                                 separators=(',', ':'))
            logging.getLogger(__name__).log(
                logging.WARNING if uncertain else logging.ERROR,
                'automation_clock_sample=%s', encoded)
            error = TransientInfrastructureFailure if uncertain else AutomationRefused
            raise error(f'{message}; clock_sample={encoded}')

        if clock is not None:
            if (not all(math.isfinite(value) for value in (*readings, inner, outer))
                    or any(left > right for left, right in zip(readings, readings[1:]))):
                refuse('monotonic clock invariant failed during database sampling',
                       reason='MONOTONIC_INVARIANT')
            if jump_lower > limit or jump_upper < -limit:
                refuse('host clock changed during database sampling',
                       reason='MATERIAL_HOST_CLOCK_CHANGE')
            if outer > limit:
                refuse('database clock sample exceeded its timing precision budget',
                       reason='SAMPLING_PRECISION', uncertain=True)
            if wall_elapsed < 0 or not inner <= wall_elapsed <= outer:
                refuse('host clock sample cannot prove timing consistency',
                       reason='HOST_CLOCK_UNCERTAIN', uncertain=True)
        if skew > limit:
            refuse(
                "host/database clock skew exceeds automation safety limit: "
                f"{skew:.3f}s > {limit:.3f}s", reason='DATABASE_CLOCK_SKEW')
        if max(abs((before - database_now).total_seconds()),
               abs((after - database_now).total_seconds())) > limit:
            refuse('database clock interval cannot prove the configured skew limit',
                   reason='DATABASE_CLOCK_UNCERTAIN', uncertain=True)
        return after

    @staticmethod
    def _exception_fingerprint(exc: BaseException) -> str:
        identity = (
            f"{type(exc).__module__}.{type(exc).__qualname__}\0{exc}")
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    def _failure_diagnostic(
            self, *, cycle: CycleRecord, phase: str, exc: BaseException,
            now: datetime) -> tuple[bool, Mapping[str, Any]]:
        """Classify one failure; unknown exceptions are terminal defects."""
        policy = PHASE_POLICIES[phase]
        prior = dict(cycle.diagnostic)
        prior_phase = str(prior.get("retry_phase", ""))
        phase_attempt = (
            int(prior.get("phase_attempt_count", 0)) + 1
            if prior_phase == phase else 1)
        first_failure = (
            str(prior.get("first_failure_at"))
            if prior_phase == phase and prior.get("first_failure_at")
            else now.isoformat())
        explicitly_transient = isinstance(
            exc, TransientInfrastructureFailure)
        max_attempts = int(getattr(self.config, policy.max_attempts_field))
        # Source waiting has a market-time boundary, not a retry-count latch.
        # No intent exists in REFRESH; existing transport recovery precedes it.
        source_wait = isinstance(exc, SourceDataPending) and phase == "REFRESH"
        pin_attempt = None
        if phase == "REFRESH" and type(exc) is RefreshPublicationPinUnavailable:
            pin_attempt = 1
            if prior_phase == phase and prior.get("exception_type") == _PUBLICATION_PIN_EXCEPTION:
                pin_attempt += int(prior.get("publication_pin_attempt_count", 0))
        busy_attempt = None
        if type(exc) in (BackupProofBusy, ExecutionEntryBackupBusy):
            busy_attempt = 1
            if prior_phase == phase and prior.get("exception_type") in {
                    _BACKUP_BUSY_EXCEPTION, _EXECUTION_ENTRY_BACKUP_BUSY_EXCEPTION}:
                busy_attempt += int(prior.get("backup_busy_attempt_count", 0))
        budget_attempt = busy_attempt or pin_attempt or phase_attempt
        if isinstance(exc, (ValidationError, DataIntegrityFailure)):
            category = "DATA_INTEGRITY"
        elif isinstance(exc, HumanInterventionRequired):
            category = "HUMAN_INTERVENTION_REQUIRED"
        elif isinstance(exc, SoftwareDefect):
            category = "SOFTWARE_DEFECT"
        elif isinstance(exc, NonRetryableCallbackRefused):
            category = "PERMANENT_OPERATIONAL_REFUSAL"
        elif isinstance(exc, PermanentOperationalRefusal):
            category = "PERMANENT_OPERATIONAL_REFUSAL"
        elif isinstance(exc, CorporateActionPending):
            category = "CORPORATE_ACTION_PENDING"
        elif source_wait:
            category = "SOURCE_DATA_PENDING"
        elif explicitly_transient:
            category = "TRANSIENT_INFRASTRUCTURE"
        else:
            category = "SOFTWARE_DEFECT"
        availability_retry = (self._unattended_recovery and explicitly_transient
                              and category != "CORPORATE_ACTION_PENDING")
        bounded_restart = (self._unattended_recovery
                           and isinstance(exc, CallbackDeadlineExceeded)
                           and phase in _RESTARTABLE_DEADLINE_PHASES)
        exhausted = (explicitly_transient and budget_attempt >= max_attempts
                     and not (source_wait or availability_retry))
        terminal = not (explicitly_transient or bounded_restart) or exhausted
        if bounded_restart:
            category = "BOUNDED_CALLBACK_RESTART"
        elif availability_retry:
            category = ("SOURCE_DATA_PENDING" if isinstance(exc, SourceDataPending)
                        else "TRANSIENT_INFRASTRUCTURE")
        elif exhausted and category == "TRANSIENT_INFRASTRUCTURE":
            category = "TRANSIENT_RETRY_EXHAUSTED"
        diagnostic = {
            "callback_failure": category,
            "retry_phase": phase,
            "phase_attempt_count": phase_attempt,
            "phase_max_attempts": max_attempts,
            "first_failure_at": first_failure,
            "latest_failure_at": now.isoformat(),
            "exception_type": (
                f"{type(exc).__module__}.{type(exc).__qualname__}"),
            "exception_fingerprint": self._exception_fingerprint(exc),
        }
        failure_domain = _failure_domain(exc)
        if failure_domain:
            diagnostic["failure_domain"] = failure_domain
        if pin_attempt is not None:
            diagnostic["publication_pin_attempt_count"] = pin_attempt
        if busy_attempt is not None:
            diagnostic["backup_busy_attempt_count"] = busy_attempt
            diagnostic["backup_busy_reason"] = exc.reason.value
        if bounded_restart:
            diagnostic.update(bounded_checkpoint_restart=True, terminal_reason=None)
        if availability_retry:
            diagnostic.update(availability_retry_unbounded=True, terminal_reason=None)
            if phase == "REFRESH":
                from sentinel.feed.source_probe import coverage_hint
                hint = coverage_hint(str(exc)) or prior.get("source_probe")
                if hint is not None:
                    diagnostic["source_probe"] = hint
        return terminal, diagnostic

    def _record_retry(
            self, conn, *, now: datetime, cycle: CycleRecord, permit,
            phase: str, exc: BaseException, failure_code: str | None,
            failure_detail: str | None,
            recovery_transition: bool = False,
            source_completion_hint: SourceCompletionHint | None = None,
            result_diagnostic: Mapping[str, Any] | None = None,
            last_clean_reconciliation_id: str | None = None) -> TickResult:
        explicit_result = result_diagnostic is not None
        reason = str(exc)
        if (self._unattended_recovery and not explicit_result and phase == "EXECUTE"
                and isinstance(exc, CallbackDeadlineExceeded)):
            # A killed executor may already have crossed transport. Read the
            # original command journal immediately before considering any send.
            terminal = False
            to_state = CycleState.RECONCILING
            retry_at = now
            diagnostic = {
                "callback_failure": "EXECUTE_TIMEOUT_REQUIRES_RECOVERY",
                "retry_phase": "RECOVER",
                "latest_failure_at": now.isoformat(),
                "exception_type": f"{type(exc).__module__}.{type(exc).__qualname__}",
                "exception_fingerprint": self._exception_fingerprint(exc),
                "direct_execution_retry_permitted": False,
            }
            reason = ("execution callback deadline exceeded; fresh broker "
                      "reconciliation is required before any further transport")
        else:
            terminal, classified = self._failure_diagnostic(
                cycle=cycle, phase=phase, exc=exc, now=now)
            if phase == "EXECUTE" and not explicit_result:
                # Only the exact backup admission refusal proves this callback
                # could not transport. A prior unresolved command still wins.
                terminal = False
                if (self._unattended_recovery
                        and type(exc) is ExecutionEntryBackupBusy
                        and cycle.broker == "alpaca"
                        and cycle.last_fence_token == permit.fence_token
                        and self._execution_is_fresh(now=now, cycle=cycle)
                        and not in_flight_commands(conn, DeploymentIdentity(
                            deployment_id=cycle.deployment_id, broker=cycle.broker,
                            broker_account_id=cycle.broker_account_id,
                            takeover_epoch=cycle.takeover_epoch))):
                    to_state = CycleState.RETRY_WAIT
                    classified["execution_entry_transport_unstarted"] = True
                    classified["original_execution_deadline_at"] = (
                        self._latest_new_execution_at(cycle).isoformat())
                else:
                    to_state = CycleState.RECONCILING
            else:
                policy = PHASE_POLICIES[phase]
                to_state = policy.terminal_state if terminal else policy.retry_state
            retry_attempt = classified.get("backup_busy_attempt_count") or int(
                classified.get("publication_pin_attempt_count", classified["phase_attempt_count"]))
            retry_at = None if terminal else self._retry_at(now, retry_attempt)
            if retry_at is not None:
                if type(exc) in (BackupProofBusy, ExecutionEntryBackupBusy):
                    retry_at = min(retry_at, now + timedelta(seconds=BUSY_RETRY_MAX_SECONDS))
                retry_at = max(retry_at, now + timedelta(
                    seconds=getattr(exc, "retry_after_seconds", 0)))
                if (phase == 'REFRESH' and type(exc) is ClosingDataPending
                        and source_completion_hint is not None
                        and source_completion_hint.attestation_row is None
                        and cycle.prepare_at <= now < cycle.execution_open_at):
                    # The pointer poll can wake these retries early; a timer
                    # still bounds discovery when the producer stops advancing.
                    check_at = now + timedelta(seconds=min(60, self.config.retry_max_seconds))
                    deadlines = (cycle.execution_open_at, exc.publisher_deadline_at,
                                 exc.worker_deadline_at)
                    if all(deadline is None or check_at < deadline for deadline in deadlines):
                        retry_at = max(retry_at, check_at)
                if phase == 'REFRESH' and type(exc) is ClosingDataPending and exc.recheck_at is not None:
                    retry_at = min(retry_at, max(now, exc.recheck_at))
            diagnostic = {
                **(result_diagnostic or {}), **classified,
                "next_retry_at": retry_at.isoformat() if retry_at else None,
                "terminal_reason": None,
            }
            if terminal:
                diagnostic["terminal_reason"] = ("TRANSIENT_RETRY_EXHAUSTED" if explicit_result
                                                 else str(classified["callback_failure"]))
            else:
                diagnostic["notifier_action"] = TickAction.RETRY_SCHEDULED.value
            if not terminal and phase == "REFRESH":
                if (source_completion_hint is not None and (isinstance(exc, SourceDataPending)
                        or type(exc) is RefreshPublicationPinUnavailable)):
                    diagnostic["source_completion_hint"] = source_completion_hint.model_dump(mode="json")
                if type(exc) is ClosingDataPending:
                    from sentinel.automation.closing_data_notifications import marker
                    closing_wait = marker(cycle=cycle, observed_at=now, next_retry_at=retry_at,
                        publisher_deadline_at=exc.publisher_deadline_at,
                        worker_deadline_at=exc.worker_deadline_at)
                    if closing_wait is not None:
                        diagnostic["closing_data_wait"] = closing_wait
            if (not terminal and phase == 'PREFLIGHT_RECOVER'
                    and type(exc) is PreflightPublicationPinUnavailable
                    and exc.publisher_deadline_at is not None):
                from sentinel.automation.closing_data_notifications import marker
                closing_wait = marker(cycle=cycle, observed_at=now, next_retry_at=retry_at,
                    publisher_deadline_at=exc.publisher_deadline_at)
                if closing_wait is not None:
                    diagnostic['closing_data_wait'] = closing_wait
        changes = {
            "next_wake_at": retry_at,
            "failure_code": failure_code,
            "failure_detail": failure_detail,
            "diagnostic": diagnostic,
        }
        if explicit_result:
            changes["last_clean_reconciliation_id"] = last_clean_reconciliation_id
        if recovery_transition:
            if (not terminal and cycle.state is CycleState.RETRY_WAIT
                    and cycle.control_generation == permit.control_generation):
                cycle = store.transition_cycle(
                    conn, permit=permit, cycle_id=cycle.cycle_id,
                    to_state=CycleState.RECONCILING)
            cycle = self._recover_transition(
                conn, permit=permit, cycle=cycle,
                to_state=to_state, **changes)
        else:
            cycle = store.transition_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id,
                to_state=to_state, **changes)
        return TickResult(
            action=(TickAction.BLOCKED if terminal
                    else TickAction.RETRY_SCHEDULED),
            cycle=cycle, permit=permit, reason=reason)

    def _handle_callback_failure(
            self, conn, *, now: datetime, cycle: CycleRecord, permit,
            phase: str, exc: BaseException,
            recovery_transition: bool = False,
            source_completion_hint: SourceCompletionHint | None = None) -> TickResult:
        if type(exc) is NativeFeePostingWait and phase in {
                "PREFLIGHT_RECOVER", "PREPARE", "EXECUTE", "RECOVER"}:
            pre_open = phase in {"PREFLIGHT_RECOVER", "PREPARE"}
            deadline = (cycle.execution_open_at if pre_open
                        else self._latest_new_execution_at(cycle))
            return self._record_native_fee_wait(
                conn, now=now, cycle=cycle, permit=permit, phase=phase,
                deadline=deadline, exc=exc,
                recovery_transition=recovery_transition)
        return self._record_retry(
            conn, now=now, cycle=cycle, permit=permit, phase=phase, exc=exc,
            failure_code=type(exc).__name__, failure_detail=str(exc)[:4000],
            recovery_transition=recovery_transition, source_completion_hint=source_completion_hint)

    def _record_native_fee_wait(
            self, conn, *, now: datetime, cycle: CycleRecord, permit,
            phase: str, deadline: datetime, exc: NativeFeePostingWait,
            recovery_transition: bool) -> TickResult:
        # Re-enter through broker reconciliation after any execution callback.
        # Neither a retry nor a replacement lease can extend this cycle's cutoff.
        retry_phase = "RECOVER" if phase == "EXECUTE" else phase
        if phase == "PREPARE" and now >= deadline:
            retry_phase = "PREFLIGHT_RECOVER"
        prior = cycle.diagnostic
        exception_type = f"{type(exc).__module__}.{type(exc).__qualname__}"
        attempts = 1
        first_failure = now.isoformat()
        if prior.get("exception_type") == exception_type and prior.get("retry_phase") == retry_phase:
            attempts += int(prior.get("phase_attempt_count", 0))
            first_failure = prior["first_failure_at"]
        retry_at = self._retry_at(now, attempts)
        if now < deadline:
            retry_at = min(retry_at, deadline)
        diagnostic = {
            "retry_phase": retry_phase,
            "callback_failure": "NATIVE_FEE_POSTING_PENDING",
            "exception_type": exception_type,
            "notifier_action": TickAction.RETRY_SCHEDULED.value,
            "phase_attempt_count": attempts,
            "first_failure_at": first_failure,
            "native_fee_posting_deadline_at": deadline.isoformat(),
        }
        changes = dict(to_state=CycleState.RETRY_WAIT, next_wake_at=retry_at,
                       failure_code=type(exc).__name__, failure_detail=str(exc)[:4000],
                       diagnostic=diagnostic)
        if (recovery_transition and cycle.state is CycleState.RETRY_WAIT
                and cycle.control_generation == permit.control_generation):
            cycle = store.transition_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id,
                to_state=CycleState.RECONCILING, failure_code=None, failure_detail=None)
        cycle = self._recover_transition(conn, permit=permit, cycle=cycle, **changes)
        return TickResult(action=TickAction.RETRY_SCHEDULED, cycle=cycle, permit=permit,
                          reason=str(exc))

    def _handle_retry_result(
            self, conn, *, now: datetime, cycle: CycleRecord, permit,
            phase: str, failure_code: str | None,
            failure_detail: str | None, result_diagnostic: Mapping[str, Any],
            last_clean_reconciliation_id: str | None = None,
            recovery_transition: bool = False) -> TickResult:
        """Apply the same phase budget to an explicit retry result value."""
        detail = failure_detail or failure_code or f"{phase} remains incomplete"
        exc = (CorporateActionPending(detail)
               if phase in {"PREFLIGHT_RECOVER", "RECOVER"}
               and failure_code == "CORPORATE_ACTION_PENDING"
               else TransientInfrastructureFailure(detail))
        return self._record_retry(
            conn, now=now, cycle=cycle, permit=permit, phase=phase, exc=exc,
            failure_code=failure_code, failure_detail=failure_detail,
            recovery_transition=recovery_transition, result_diagnostic=result_diagnostic,
            last_clean_reconciliation_id=last_clean_reconciliation_id)

    @staticmethod
    def _recover_transition(
            conn, *, permit, cycle: CycleRecord, to_state: CycleState,
            **changes) -> CycleRecord:
        if cycle.control_generation == permit.control_generation:
            return store.transition_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id,
                to_state=to_state, **changes)
        return store.adopt_cycle(
            conn, permit=permit, cycle_id=cycle.cycle_id,
            to_state=to_state, **changes)

    @staticmethod
    def _pending_recovery_wake(cycle: CycleRecord, *, now: datetime, permit):
        if (cycle.state is CycleState.RETRY_WAIT
                and cycle.next_wake_at is not None and now < cycle.next_wake_at):
            return TickResult(action=TickAction.WAITING, cycle=cycle, permit=permit,
                              reason="durable retry wake has not arrived")
        return None

    async def _adopt_older_generation(
            self, conn, *, now: datetime, cycle: CycleRecord, permit,
            control, heartbeat_conn_factory=None, clock=None) -> TickResult:
        """Resolve one fenced obligation without ever executing its old plan."""
        integrity.validate_cycle_lineage(conn, cycle)
        if not store.cycle_recovery_capable(cycle):
            adopted = store.adopt_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id,
                to_state=CycleState.SUPERSEDED,
                failure_code="CONTROL_GENERATION_SUPERSEDED",
                failure_detail=(
                    "a later automation generation adopted this pre-transport "
                    "cycle; its plan can never be executed"),
                diagnostic={
                    "adopting_control_generation": control.generation,
                    "originating_control_generation":
                        cycle.control_generation,
                })
            return TickResult(
                action=TickAction.SUPERSEDED, cycle=adopted, permit=permit,
                reason="older-generation pre-transport cycle superseded")

        if not store.adoption_identity_matches(cycle, control):
            adopted = store.adopt_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id,
                to_state=CycleState.BLOCKED,
                failure_code="ADOPTION_ACCOUNT_IDENTITY_MISMATCH",
                failure_detail=(
                    "old-generation recovery belongs to a different "
                    "deployment, paper account, or takeover epoch"),
                diagnostic={
                    "adopting_control_generation": control.generation,
                    "originating_control_generation":
                        cycle.control_generation,
                })
            return TickResult(
                action=TickAction.BLOCKED, cycle=adopted, permit=permit,
                reason=adopted.failure_detail)

        waiting = self._pending_recovery_wake(cycle, now=now, permit=permit)
        if waiting is not None:
            return waiting
        adopted = store.adopt_cycle(
            conn, permit=permit, cycle_id=cycle.cycle_id)
        if store.cycle_preflight_recovery_pending(adopted):
            return await self._run_preflight_recover(
                conn, now=now, cycle=adopted, permit=permit,
                heartbeat_conn_factory=heartbeat_conn_factory,
                supersede_on_success=True, clock=clock)
        return await self._run_recover(
            conn, now=now, cycle=adopted, permit=permit,
            heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)

    async def _invoke(
            self, callback, context: CycleContext, *, permit, phase: str,
            heartbeat_conn_factory=None):
        """Invoke with a bounded, independently renewed leadership lease.

        Callback liveness is controlled by the dedicated fingerprinted
        ``callback_deadline_seconds`` policy. Retry backoff remains independent.
        """
        if self.before_callback is not None:
            with opening_stage_log.callback_startup(phase, "idle_observer_handoff"):
                self.before_callback()
        deadline_seconds = self.config.callback_deadline_seconds
        if heartbeat_conn_factory is not None and not inspect.iscoroutinefunction(
                callback):
            raise NonRetryableCallbackRefused(
                f"{phase} production callback must be asynchronous; synchronous "
                "work requires a separately supervised killable process")

        stopped = threading.Event()
        heartbeat_errors: list[BaseException] = []
        authority_errors: list[BaseException] = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + deadline_seconds
        heartbeat_failed = asyncio.Event()

        def remaining():
            return max(0.0, deadline - loop.time())

        def signal_heartbeat_failure(exc: BaseException) -> None:
            heartbeat_errors.append(exc)
            loop.call_soon_threadsafe(heartbeat_failed.set)

        def authority_observer():
            while not stopped.wait(CALLBACK_AUTHORITY_SECONDS):
                try:
                    if context.cancellation.cancelled:
                        return
                    self.callback_authority(context, stopped)
                except BaseException as exc:
                    if not stopped.is_set():
                        authority_errors.append(exc)
                        loop.call_soon_threadsafe(heartbeat_failed.set)
                    return

        def heartbeat() -> None:
            # Created in this parent thread after the callback child was forked.
            # Reuse removes connection startup from every fenced renewal.
            heartbeat_conn = None
            try:
                while not stopped.wait(self.config.heartbeat_seconds):
                    try:
                        if stopped.is_set() or context.cancellation.cancelled:
                            return
                        if heartbeat_conn is None:
                            heartbeat_conn = heartbeat_conn_factory()
                            if heartbeat_conn is None:
                                raise StaleLeaderRefused(
                                    "heartbeat factory supplied no owned connection")
                        # Existing bounded SQL and the current permit remain
                        # authoritative; a failed connection is never retried.
                        if stopped.is_set() or context.cancellation.cancelled:
                            return
                        # Retain the final revocation check immediately at the
                        # renewal boundary after connection admission.
                        if stopped.is_set() or context.cancellation.cancelled:
                            return
                        store.heartbeat_lease(
                            heartbeat_conn, permit=permit,
                            lease_seconds=self.config.lease_seconds, callback=True)
                        if stopped.is_set() or context.cancellation.cancelled:
                            return
                    except BaseException as exc:                  # noqa: BLE001
                        signal_heartbeat_failure(exc)
                        return
            finally:
                if heartbeat_conn is not None:
                    try:
                        heartbeat_conn.close()
                    except BaseException as exc:                  # noqa: BLE001
                        signal_heartbeat_failure(exc)

        worker = None
        worker_started = False
        authority_worker = None
        callback_process = None
        parent_channel = None
        child_channel = None
        callback_task = None
        deadline_task = None
        heartbeat_task = None

        async def invoke_callback():
            if callback_process is not None:
                try:
                    assert parent_channel is not None
                    payload = await _receive_callback_packet(parent_channel)
                    return _CallbackOutcome(value=_decode_child_callback(payload))
                except BaseException as exc:                  # noqa: BLE001
                    return _CallbackOutcome(error=exc)
            try:
                context.require_active()
                if inspect.iscoroutinefunction(callback):
                    value = await callback(context)
                else:
                    value = await loop.run_in_executor(None, callback, context)
                    value = await _resolve(value)
                return _CallbackOutcome(value=value)
            except BaseException as exc:                      # noqa: BLE001
                return _CallbackOutcome(error=exc)

        try:
            if heartbeat_conn_factory is not None:
                with opening_stage_log.callback_startup(phase, "callback_registration"):
                    try:
                        start_conn = heartbeat_conn_factory()
                        if start_conn is None:
                            raise StaleLeaderRefused(
                                "heartbeat factory supplied no owned startup connection")
                    except BaseException as exc:                  # noqa: BLE001
                        raise StaleLeaderRefused(
                            f"{phase} callback heartbeat failed before start: "
                            f"{exc}") from exc
                    try:
                        context.require_active()
                        store.register_instance(
                            start_conn, instance_id=self.holder_id,
                            state=f"{phase}_CALLBACK", next_wake_at=None,
                            callback_deadline_seconds=deadline_seconds)
                    except BaseException as exc:                  # noqa: BLE001
                        raise StaleLeaderRefused(
                            f"{phase} callback heartbeat failed before start: "
                            f"{exc}") from exc
                    finally:
                        try:
                            start_conn.close()
                        except BaseException as exc:                # noqa: BLE001
                            raise StaleLeaderRefused(
                                f"{phase} callback heartbeat failed before "
                                f"start: {exc}") from exc
                if not remaining():
                    raise CallbackDeadlineExceeded(f"{phase} callback registration exhausted its budget")
                try:
                    process_context = multiprocessing.get_context("fork")
                except ValueError as exc:
                    raise SoftwareDefect(
                        "production callback supervision requires fork process "
                        "support") from exc
                context.cancellation.bind_process_event(process_context.Event())
                process_group_ready = process_context.Event()
                parent_channel, child_channel = process_context.Pipe(duplex=False)
                callback_process = process_context.Process(
                    target=_callback_child,
                    args=(callback, context, child_channel, os.getpid(),
                          process_group_ready, phase, deadline),
                    name=f"sentinel-callback-{phase.lower()}")
                with opening_stage_log.callback_startup(phase, "fork"):
                    callback_process.start()
                callback_process._sentinel_process_group_ready = (  # noqa: SLF001
                    process_group_ready)
                with opening_stage_log.callback_startup(phase, "process_group"):
                    ready = process_group_ready.wait(timeout=min(1, remaining()))
                    if not remaining():
                        raise CallbackDeadlineExceeded(f"{phase} callback startup exhausted its budget")
                    if not ready:
                        _kill_callback_process(callback_process)
                        raise SoftwareDefect(
                            "callback process group did not become ready")
                child_channel.close()
                child_channel = None
                worker = threading.Thread(
                    target=heartbeat,
                    name=f"sentinel-heartbeat-{self.holder_id}", daemon=True)
                worker.start()
                worker_started = True
                if self.callback_authority is not None:
                    authority_worker = threading.Thread(target=authority_observer,
                        name=f"sentinel-callback-authority-{self.holder_id}", daemon=True)
                    authority_worker.start()

            callback_task = asyncio.create_task(invoke_callback())
            deadline_task = asyncio.create_task(asyncio.sleep(remaining()))
            heartbeat_task = asyncio.create_task(heartbeat_failed.wait())
            done, _pending = await asyncio.wait(
                {callback_task, deadline_task, heartbeat_task},
                return_when=asyncio.FIRST_COMPLETED)
            if (callback_task in done and deadline_task not in done
                    and heartbeat_task not in done and not authority_errors and remaining()):
                outcome = callback_task.result()
                if outcome.error is not None:
                    raise outcome.error
                context.require_active()
                return outcome.value
            heartbeat_lost = heartbeat_task in done and heartbeat_errors
            reason = (f"{phase} callback authority validation failed: {authority_errors[0]}"
                if authority_errors else
                f"{phase} callback heartbeat failed: {heartbeat_errors[0]}"
                if heartbeat_lost else
                f"{phase} callback exceeded bounded runtime {deadline_seconds}s")
            context.cancellation.cancel(reason)
            callback_task.cancel()
            callback_task.add_done_callback(_consume_background_result)
            _kill_callback_process(callback_process)
            if authority_errors:
                raise authority_errors[0]
            if heartbeat_lost:
                raise StaleLeaderRefused(reason)
            raise CallbackDeadlineExceeded(reason)
        except BaseException as exc:                            # noqa: BLE001
            if callback_task is not None and not callback_task.done():
                context.cancellation.cancel(
                    f"{phase} callback invocation stopped: "
                    f"{type(exc).__name__}")
                callback_task.cancel()
                callback_task.add_done_callback(
                    _consume_background_result)
            _kill_callback_process(callback_process)
            raise
        finally:
            stopped.set()
            _kill_callback_process(callback_process)
            authority_stuck = False
            if authority_worker is not None:
                authority_worker.join(timeout=3)
                if authority_worker.is_alive():
                    context.cancellation.cancel(f"{phase} authority observer did not stop")
                    _kill_callback_process(callback_process)
                    authority_stuck = True
            for task in (deadline_task, heartbeat_task):
                if task is not None:
                    task.cancel()
            if worker is not None and worker_started:
                worker.join(timeout=1)
                if worker.is_alive():
                    context.cancellation.cancel(
                        f"{phase} heartbeat supervisor failed to stop")
                    _kill_callback_process(callback_process)
                    raise SupervisorIntegrityFailure(
                        f"{phase} heartbeat supervisor did not stop within "
                        "the certified boundary")
            if child_channel is not None:
                child_channel.close()
            if parent_channel is not None:
                parent_channel.close()
            if authority_stuck:
                raise SupervisorIntegrityFailure(f"{phase} authority observer did not stop")
            if heartbeat_errors and not context.cancellation.cancelled:
                reason = f"{phase} callback heartbeat cleanup failed: {heartbeat_errors[0]}"
                context.cancellation.cancel(reason)
                raise StaleLeaderRefused(reason) from heartbeat_errors[0]

    async def _invoke_phase(
            self, phase: str, context: CycleContext, *, permit,
            heartbeat_conn_factory=None):
        policy = PHASE_POLICIES[phase]
        callback = getattr(self, policy.callback_attribute)
        return await self._invoke(
            callback, context, permit=permit, phase=phase,
            heartbeat_conn_factory=heartbeat_conn_factory)

    async def tick(
            self, conn, *, now: datetime,
            heartbeat_conn_factory=None,
            clock: Callable[[], datetime] | None = None,
            _idle_pulse: tuple[LeaderPermit, datetime, float] | None = None) -> TickResult:
        """Advance at most one callback boundary.

        Disabled and killed states return before lease acquisition and before
        either injected callable. The caller may continue alert delivery;
        alerts intentionally do not depend on trading authority.
        """
        now = _utc(now)
        validated_lineage: dict[str, Mapping[str, Any]] = {}

        def validate_lineage(candidate: CycleRecord) -> None:
            # Multiple discovery paths can return the exact same materialized
            # cycle in one tick. A changed row must still prove its events;
            # no result survives this tick or replaces execution revalidation.
            observed = candidate.model_dump(mode="json")
            if validated_lineage.get(candidate.cycle_id) != observed:
                integrity.validate_cycle_lineage(conn, candidate)
                validated_lineage[candidate.cycle_id] = observed

        control = store.load_control(conn)
        if not control.enabled:
            return TickResult(
                action=TickAction.INERT,
                reason="automation is durably disabled")
        if control.kill_switch_engaged:
            action = store.control_generation_action(
                conn, generation=control.generation)
            conn.rollback()
            reason = "automation kill switch is engaged"
            if action == "KILL_ENGAGED":
                reason = (
                    "automation emergency kill was explicitly engaged at "
                    f"generation {control.generation}")
            return TickResult(
                action=TickAction.INERT,
                reason=reason)
        if control.config_sha256 != self.config.fingerprint:
            observed_generation = control.generation
            expected_config = control.config_sha256
            try:
                killed = store.engage_config_mismatch_kill(
                    conn, expected_generation=observed_generation,
                    expected_config_sha256=str(expected_config),
                    actual_config_sha256=self.config.fingerprint)
            except StaleLeaderRefused:
                return TickResult(
                    action=TickAction.INERT,
                    reason="automation control changed during config fencing")
            return TickResult(
                action=TickAction.BLOCKED,
                reason=(
                    "automation configuration differs from activation; "
                    f"generation {killed.generation} is durably killed"))

        if heartbeat_conn_factory is not None:
            try:
                sampled_now = self._assert_clock_skew(
                    now=now, conn_factory=heartbeat_conn_factory, clock=clock)
            except TransientInfrastructureFailure as exc:
                conn.rollback()
                return TickResult(action=TickAction.WAITING, reason=str(exc))
            if sampled_now is not None:
                now = sampled_now

        fenced_control = None
        try:
            # run() already recorded visible progress immediately before this
            # tick. Re-prove the database-time fence without writing it again
            # while that exact idle pulse is young and the opening is still
            # ahead. Slow work and phase entry use the ordinary renewal.
            if (_idle_pulse is not None and now < _idle_pulse[1]
                    and 0 <= time.monotonic() - _idle_pulse[2] < self.config.heartbeat_seconds):
                try:
                    permit, fenced_control = store.require_leader_with_control(conn, _idle_pulse[0])
                except StaleLeaderRefused:
                    conn.rollback()
                    return TickResult(action=TickAction.WAITING,
                        reason="idle progress no longer holds the live leader fence")
            else:
                permit = store.acquire_lease(
                    conn, holder_id=self.holder_id,
                    lease_seconds=self.config.lease_seconds,
                    instance_state=TickAction.WAITING.value,
                    respect_parked_owner=getattr(self, '_released_wait_enabled', False),
                    next_wake_at=now + timedelta(seconds=min(
                        self.config.heartbeat_seconds,self.config.control_poll_seconds)))
        except store.ParkedSchedulerAlreadyOwned as exc:
            conn.rollback()
            return TickResult(action=TickAction.WAITING, reason=str(exc))
        except WriterLockUnavailable:
            # This acquisition failed before leadership or financial mutation.
            # Keep the same worker and its bounded scheduler wake; never steal
            # the writer lock or classify later mutation failures as this wait.
            conn.rollback()
            return TickResult(
                action=TickAction.WAITING,
                reason="canonical writer lock is busy; leadership was not acquired")
        control = fenced_control if fenced_control is not None else store.load_control(conn)
        obligation = self._schedule(now)

        inherited = store.oldest_nonterminal_other_generation_cycle(
            conn, control_generation=control.generation)
        conn.rollback()
        if inherited is not None:
            return await self._adopt_older_generation(
                conn, now=now, cycle=inherited, permit=permit,
                control=control,
                heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)

        blocked = store.blocked_cycle_for_generation(
            conn, control_generation=control.generation)
        if blocked is not None:
            validate_lineage(blocked)
            return TickResult(
                action=TickAction.BLOCKED, cycle=blocked, permit=permit,
                reason=(
                    "the current activation generation has a blocked cycle; "
                    "an explicit operator deactivate/reactivate boundary is "
                    "required before a later session can proceed"))
        idle_subject = None
        if (_idle_pulse is not None and now < _idle_pulse[1]
                and control.broker in (ALPACA_PAPER_BROKER, ALPACA_LIVE_BROKER)):
            idle_spec = self._spec(control, obligation)
            if self.config.debug_window_for(idle_spec) is None:
                witness = store.idle_cycle_witness(conn, idle_spec)
                if witness is not None:
                    idle_subject = (idle_spec, permit.holder_id, permit.fence_token, witness)
                    parked = getattr(self, '_idle_cycle_proof', None)
                    if (parked is not None and parked[0] == idle_subject
                            and (parked[1].state.terminal or now < parked[1].execute_at)):
                        conn.rollback()
                        cycle = parked[1].model_copy(deep=True)
                        return TickResult(action=TickAction.WAITING, cycle=cycle, permit=permit,
                            reason=(f"cycle is {cycle.state.value}" if cycle.state.terminal
                                    else "effective-session execution wake has not arrived"))
        self._idle_cycle_proof = None
        prior = store.latest_cycle(conn)
        conn.rollback()
        if prior is not None:
            validate_lineage(prior)
        if (prior is not None
                and prior.decision_session < obligation.decision_session
                and not prior.state.terminal):
            retry_phase = str(prior.diagnostic.get("retry_phase", ""))
            if store.cycle_preflight_recovery_pending(prior):
                return await self._run_preflight_recover(
                    conn, now=now, cycle=prior, permit=permit,
                    heartbeat_conn_factory=heartbeat_conn_factory,
                    supersede_on_success=True, clock=clock)
            if store.cycle_transport_capable(prior):
                recovery = await self._run_recover(
                    conn, now=now, cycle=prior, permit=permit,
                    heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)
                if (recovery.cycle is None
                        or recovery.cycle.state is not CycleState.SUCCEEDED):
                    return recovery
                return recovery

            pre_transport = {
                CycleState.DISCOVERED,
                CycleState.REFRESHING_DATA,
                CycleState.PREPARING,
                CycleState.PLAN_READY,
                CycleState.WAITING_OPEN,
            }
            stale_pre_transport_retry = (
                prior.state is CycleState.RETRY_WAIT
                and retry_phase in {"", "PREPARE", "REFRESH"})
            if ((prior.state in pre_transport or stale_pre_transport_retry)
                    and now >= prior.execution_close_at):
                prior = store.transition_cycle(
                    conn, permit=permit, cycle_id=prior.cycle_id,
                    to_state=CycleState.SUPERSEDED,
                    failure_code="MISSED_EXECUTION_WINDOW",
                    failure_detail=(
                        "a newer closed decision session exists; the old plan "
                        "will never be executed"),
                    diagnostic={"newest_decision_session":
                                obligation.decision_session.isoformat()})
                return TickResult(
                    action=TickAction.SUPERSEDED, cycle=prior,
                    permit=permit,
                    reason="older plan missed its execution window")
            else:
                return TickResult(
                    action=TickAction.BLOCKED, cycle=prior, permit=permit,
                    reason=(
                        "an older cycle has unresolved execution or remains "
                        "inside its execution window; recovery precedes catch-up"))

        unresolved = store.oldest_unresolved_transport_cycle(
            conn, before_session=obligation.decision_session)
        conn.rollback()
        if unresolved is not None:
            validate_lineage(unresolved)
            phase = str(unresolved.diagnostic.get("retry_phase", ""))
            if store.cycle_preflight_recovery_pending(unresolved):
                return await self._run_preflight_recover(
                    conn, now=now, cycle=unresolved, permit=permit,
                    heartbeat_conn_factory=heartbeat_conn_factory,
                    supersede_on_success=True, clock=clock)
            if (unresolved.state in {
                    CycleState.EXECUTING, CycleState.RECONCILING}
                    or phase in {
                        "EXECUTE", "RECOVER"}):
                return await self._run_recover(
                    conn, now=now, cycle=unresolved, permit=permit,
                    heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)

        latest = store.latest_cycle(conn)
        conn.rollback()
        if latest is not None:
            validate_lineage(latest)
        if (latest is not None and latest.state.terminal
                and latest.control_generation != control.generation
                and latest.decision_session == obligation.decision_session
                and store.prospective_predecessors(
                    conn, spec=self._spec(control, obligation), now=now,
                    config=self.config) is None):
            return TickResult(
                action=TickAction.WAITING, cycle=latest, permit=permit,
                reason=(
                    "this decision-session obligation was terminalized by a "
                    "generation boundary; no replacement old plan is created"))

        try:
            cycle = store.create_cycle(
                conn, permit=permit, spec=self._spec(control, obligation), now=now,
                config=self.config)
        except store.CycleCreationBusy:
            conn.rollback()
            return TickResult(action=TickAction.WAITING, permit=permit,
                              reason="canonical writer became busy before cycle creation")
        except ProspectiveReplacementRefused as exc:
            conn.rollback()
            return TickResult(action=TickAction.WAITING, permit=permit,
                              reason=str(exc))
        validate_lineage(cycle)
        if (idle_subject is not None and cycle.cycle_id == witness[0]
                and (cycle.state.terminal or (cycle.state is CycleState.WAITING_OPEN and now < cycle.execute_at))
                and store.idle_cycle_witness(conn, idle_spec) == witness):
            self._idle_cycle_proof = (idle_subject, cycle.model_copy(deep=True))
        if cycle.state.terminal:
            return TickResult(
                action=TickAction.WAITING, cycle=cycle, permit=permit,
                reason=f"cycle is {cycle.state.value}")

        if (store.cycle_recovery_capable(cycle)
                and cycle.last_fence_token != permit.fence_token):
            if store.cycle_preflight_recovery_pending(cycle):
                return await self._run_preflight_recover(
                    conn, now=now, cycle=cycle, permit=permit,
                    heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)
            return await self._run_recover(
                conn, now=now, cycle=cycle, permit=permit,
                heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)

        advancing_source = None
        if cycle.state is CycleState.RETRY_WAIT:
            if cycle.next_wake_at is not None and now < cycle.next_wake_at:
                advancing_source = self._advanced_source_completion(cycle, now=now)
                if advancing_source is None and not self._advanced_backup_proof(cycle, now=now):
                    return TickResult(
                        action=TickAction.WAITING, cycle=cycle, permit=permit,
                        reason="durable retry wake has not arrived")
            retry_phase = str(cycle.diagnostic.get("retry_phase", "PREPARE"))
            late_fee_preparation = (retry_phase == "PREPARE"
                and cycle.diagnostic.get("callback_failure") == "NATIVE_FEE_POSTING_PENDING"
                and now >= cycle.execution_open_at)
            if retry_phase == "PREFLIGHT_RECOVER" or late_fee_preparation:
                return await self._run_preflight_recover(
                    conn, now=now, cycle=cycle, permit=permit,
                    heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)
            if retry_phase == "REFRESH":
                cycle = store.transition_cycle(
                    conn, permit=permit, cycle_id=cycle.cycle_id,
                    to_state=CycleState.REFRESHING_DATA,
                    increment_attempt=True, next_wake_at=None,
                    failure_code=None, failure_detail=None)
            elif retry_phase == "RECOVER":
                return await self._run_recover(
                    conn, now=now, cycle=cycle, permit=permit,
                    heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)
            elif retry_phase == "EXECUTE":
                if now < cycle.execute_at:
                    return TickResult(
                        action=TickAction.WAITING, cycle=cycle, permit=permit,
                        reason="effective-session execution wake has not arrived")
                if self._transport_expired(now=now, cycle=cycle):
                    return await self._run_recover(
                        conn, now=now, cycle=cycle, permit=permit,
                        heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)
                cycle = store.transition_cycle(
                    conn, permit=permit, cycle_id=cycle.cycle_id,
                    to_state=CycleState.EXECUTING, increment_attempt=True,
                    next_wake_at=None, failure_code=None, failure_detail=None)
            else:
                cycle = store.transition_cycle(
                    conn, permit=permit, cycle_id=cycle.cycle_id,
                    to_state=CycleState.PREPARING, increment_attempt=True,
                    next_wake_at=None, failure_code=None, failure_detail=None)

        if cycle.state is CycleState.DISCOVERED:
            if now < cycle.prepare_at:
                return TickResult(
                    action=TickAction.WAITING, cycle=cycle, permit=permit,
                    reason="publication-delay preparation wake has not arrived")
            return await self._run_preflight_recover(
                conn, now=now, cycle=cycle, permit=permit,
                heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)

        if cycle.state is CycleState.REFRESHING_DATA:
            return await self._run_refresh(
                conn, now=now, cycle=cycle, permit=permit,
                heartbeat_conn_factory=heartbeat_conn_factory, clock=clock,
                advancing_source=advancing_source)

        if cycle.state is CycleState.PREPARING:
            return await self._run_prepare(conn, now=now, cycle=cycle,
                                           permit=permit,
                                           heartbeat_conn_factory=
                                               heartbeat_conn_factory, clock=clock)

        if cycle.state is CycleState.PLAN_READY:
            cycle = store.transition_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id,
                to_state=CycleState.WAITING_OPEN,
                opening_cutoffs=self._opening_cutoffs(cycle),
                next_wake_at=cycle.execute_at)

        if cycle.state is CycleState.WAITING_OPEN:
            if now < cycle.execute_at:
                return TickResult(
                    action=TickAction.WAITING, cycle=cycle, permit=permit,
                    reason="effective-session execution wake has not arrived")
            if (self._purchase_window_expired(now=now, cycle=cycle)
                    and self._reduction_window_open(now=now, cycle=cycle)):
                cycle = store.transition_cycle(
                    conn, permit=permit, cycle_id=cycle.cycle_id,
                    to_state=CycleState.RECONCILING, next_wake_at=None)
                return await self._run_recover(
                    conn, now=now, cycle=cycle, permit=permit,
                    heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)
            if self._execution_expired(now=now, cycle=cycle):
                failure_code = (
                    "MISSED_EXECUTION_WINDOW"
                    if now >= cycle.execution_close_at
                    else "MAX_EXECUTION_LATENESS_EXCEEDED")
                cycle = store.transition_cycle(
                    conn, permit=permit, cycle_id=cycle.cycle_id,
                    to_state=CycleState.SUPERSEDED,
                    next_wake_at=None,
                    failure_code=failure_code,
                    failure_detail=(
                        "the certified fresh-execution window expired before "
                        "new transport was initiated"))
                return TickResult(
                    action=TickAction.SUPERSEDED, cycle=cycle, permit=permit,
                    reason="fresh execution window expired without transport")
            cycle = store.transition_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id,
                to_state=CycleState.EXECUTING, increment_attempt=True,
                next_wake_at=None)

        if cycle.state is CycleState.RECONCILING:
            return await self._run_recover(
                conn, now=now, cycle=cycle, permit=permit,
                heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)

        if cycle.state is CycleState.EXECUTING:
            if cycle.last_fence_token != permit.fence_token:
                integrity.validate_cycle_lineage(conn, cycle)
                cycle = store.adopt_cycle(
                    conn, permit=permit, cycle_id=cycle.cycle_id)
                return await self._run_recover(
                    conn, now=now, cycle=cycle, permit=permit,
                    heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)
            if now < cycle.execute_at:
                raise AutomationRefused(
                    "EXECUTING cycle reached executor before immutable execute_at")
            if self._transport_expired(now=now, cycle=cycle):
                integrity.validate_cycle_lineage(conn, cycle)
                return await self._run_recover(
                    conn, now=now, cycle=cycle, permit=permit,
                    heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)
            return await self._run_execute(conn, now=now, cycle=cycle,
                                           permit=permit,
                                           heartbeat_conn_factory=
                                               heartbeat_conn_factory, clock=clock)

        return TickResult(
            action=TickAction.WAITING, cycle=cycle, permit=permit,
            reason=f"no callback boundary for {cycle.state.value}")

    async def _run_refresh(
            self, conn, *, now: datetime, cycle: CycleRecord,
            permit, heartbeat_conn_factory=None, clock=None,
            advancing_source: SourceCompletionHint | None = None) -> TickResult:
        hint = advancing_source or self._source_completion(cycle)
        try:
            permit = store.require_leader(conn, permit)
            raw = await self._invoke_phase(
                "REFRESH", CycleContext(cycle=cycle, permit=permit),
                permit=permit,
                heartbeat_conn_factory=heartbeat_conn_factory)
            now = self._completed_at(now, clock)
            result = (raw if isinstance(raw, RefreshResult)
                      else RefreshResult.model_validate(raw))
            permit = store.require_leader(conn, permit)
            cycle = store.transition_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id,
                to_state=CycleState.PREPARING,
                data_version=result.data_version,
                publication_fingerprint=result.publication_fingerprint,
                diagnostic={
                    **dict(result.diagnostic),
                    "already_published": result.already_published,
                }, next_wake_at=None, failure_code=None, failure_detail=None)
            return TickResult(
                action=TickAction.REFRESHED, cycle=cycle, permit=permit)
        except StaleLeaderRefused:
            raise
        except SupervisorIntegrityFailure:
            raise
        except Exception as exc:                                  # noqa: BLE001
            store.require_leader(conn, permit)
            now = self._completed_at(now, clock)
            return self._handle_callback_failure(
                conn, now=now, cycle=cycle, permit=permit,
                phase="REFRESH", exc=exc, source_completion_hint=hint)

    async def _run_preflight_recover(
            self, conn, *, now: datetime, cycle: CycleRecord,
            permit, heartbeat_conn_factory=None,
            supersede_on_success: bool = False, clock=None) -> TickResult:
        """Prove the shared journal clean before any new publication."""
        waiting = self._pending_recovery_wake(cycle, now=now, permit=permit)
        if waiting is not None:
            return waiting
        if cycle.last_fence_token != permit.fence_token:
            cycle = store.adopt_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id)
        if (cycle.state is CycleState.RECONCILING
                and store.cycle_preflight_recovery_pending(cycle)):
            cycle = self._recover_transition(
                conn, permit=permit, cycle=cycle,
                to_state=CycleState.RETRY_WAIT,
                next_wake_at=cycle.next_wake_at,
                failure_code=cycle.failure_code,
                failure_detail=cycle.failure_detail,
                diagnostic=cycle.diagnostic)
        try:
            permit = store.require_leader(conn, permit)
            with opening_stage_log.close_preflight(self._completed_at(now, clock), cycle.next_wake_at):
                raw = await self._invoke_phase(
                    "PREFLIGHT_RECOVER",
                    CycleContext(cycle=cycle, permit=permit), permit=permit,
                    heartbeat_conn_factory=heartbeat_conn_factory)
            now = self._completed_at(now, clock)
            result = (raw if isinstance(raw, ExecuteResult)
                      else ExecuteResult.model_validate(raw))
            permit = store.require_leader(conn, permit)
            if (result.disposition is ExecuteDisposition.READY_TO_PREPARE
                    and (cycle.plan_id is not None
                         or cycle.control_generation != permit.control_generation)):
                raise NonRetryableCallbackRefused(
                    "restricted preparation readiness requires current-generation "
                    "planless preflight")
        except StaleLeaderRefused:
            raise
        except SupervisorIntegrityFailure:
            raise
        except Exception as exc:                                  # noqa: BLE001
            store.require_leader(conn, permit)
            now = self._completed_at(now, clock)
            return self._handle_callback_failure(
                conn, now=now, cycle=cycle, permit=permit,
                phase="PREFLIGHT_RECOVER", exc=exc,
                recovery_transition=True)

        debug = self.config.debug_window_for(cycle)
        cutover_after_open = (not supersede_on_success
                              and now >= cycle.execution_open_at
                              and not (debug is not None and now < debug.not_after))
        if ((supersede_on_success or cutover_after_open)
                and result.disposition in {
                    ExecuteDisposition.SUCCEEDED,
                    ExecuteDisposition.READY_TO_PREPARE,
                    ExecuteDisposition.SUPERSEDED,
                }):
            cycle = self._recover_transition(
                conn, permit=permit, cycle=cycle,
                to_state=CycleState.SUPERSEDED,
                next_wake_at=None,
                last_clean_reconciliation_id=
                    result.last_clean_reconciliation_id,
                failure_code=("DISCOVERED_AFTER_SESSION_OPEN" if cutover_after_open
                              else "STALE_PREFLIGHT_RECOVERED"),
                failure_detail=(
                    "the shared journal permits transport, but this preflight cycle "
                    "never prepared or executed a plan before its session "
                    "open or a newer decision-session obligation became due"),
                diagnostic={
                    **dict(result.diagnostic),
                    "transport_reconciliation_id": result.transport_reconciliation_id,
                    "preflight_recovery_complete": True,
                    "stale_preflight_superseded": True,
                })
            return TickResult(
                action=TickAction.SUPERSEDED, cycle=cycle, permit=permit,
                reason=cycle.failure_detail)
        if result.disposition in {
                ExecuteDisposition.SUCCEEDED,
                ExecuteDisposition.READY_TO_PREPARE}:
            cycle = store.transition_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id,
                to_state=CycleState.REFRESHING_DATA,
                next_wake_at=None, failure_code=None, failure_detail=None,
                last_clean_reconciliation_id=
                    result.last_clean_reconciliation_id,
                diagnostic={
                    **dict(result.diagnostic),
                    "transport_reconciliation_id": result.transport_reconciliation_id,
                    "preflight_recovery_complete": True,
                })
            return TickResult(
                action=TickAction.RECOVERED, cycle=cycle, permit=permit,
                reason="journal permits preparation before publication")
        if cycle.state is CycleState.RETRY_WAIT:
            if cycle.control_generation == permit.control_generation:
                cycle = store.transition_cycle(
                    conn, permit=permit, cycle_id=cycle.cycle_id,
                    to_state=CycleState.RECONCILING)
        if result.disposition is ExecuteDisposition.BLOCKED:
            cycle = self._recover_transition(
                conn, permit=permit, cycle=cycle,
                to_state=CycleState.BLOCKED, next_wake_at=None,
                last_clean_reconciliation_id=
                    result.last_clean_reconciliation_id,
                failure_code=result.failure_code,
                failure_detail=result.failure_detail,
                diagnostic=result.diagnostic)
            return TickResult(
                action=TickAction.BLOCKED, cycle=cycle, permit=permit,
                reason=result.failure_detail or result.failure_code)
        return self._handle_retry_result(
            conn, now=now, cycle=cycle, permit=permit,
            phase="PREFLIGHT_RECOVER",
            failure_code=result.failure_code,
            failure_detail=(result.failure_detail
                            or "journal recovery is incomplete before publication"),
            result_diagnostic=result.diagnostic,
            last_clean_reconciliation_id=result.last_clean_reconciliation_id,
            recovery_transition=True)

    async def _run_recover(
            self, conn, *, now: datetime, cycle: CycleRecord,
            permit, heartbeat_conn_factory=None, clock=None) -> TickResult:
        """Read-only broker recovery; this callback is never the executor."""
        waiting = self._pending_recovery_wake(cycle, now=now, permit=permit)
        if waiting is not None:
            return waiting
        if cycle.last_fence_token != permit.fence_token:
            cycle = store.adopt_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id)
        try:
            permit = store.require_leader(conn, permit)
            raw = await self._invoke_phase(
                "RECOVER", CycleContext(cycle=cycle, permit=permit),
                permit=permit,
                heartbeat_conn_factory=heartbeat_conn_factory)
            now = self._completed_at(now, clock)
            result = (raw if isinstance(raw, ExecuteResult)
                      else ExecuteResult.model_validate(raw))
            permit = store.require_leader(conn, permit)
            if result.disposition is ExecuteDisposition.READY_TO_PREPARE:
                raise NonRetryableCallbackRefused(
                    "preparation readiness cannot complete plan recovery")
        except StaleLeaderRefused:
            raise
        except SupervisorIntegrityFailure:
            raise
        except Exception as exc:                                  # noqa: BLE001
            store.require_leader(conn, permit)
            now = self._completed_at(now, clock)
            return self._handle_callback_failure(
                conn, now=now, cycle=cycle, permit=permit,
                phase="RECOVER", exc=exc, recovery_transition=True)

        common = {
            "last_clean_reconciliation_id":
                result.last_clean_reconciliation_id,
            "failure_code": result.failure_code,
            "failure_detail": result.failure_detail,
            "diagnostic": result.diagnostic,
        }
        if result.disposition is ExecuteDisposition.SUCCEEDED:
            if (cycle.control_generation == permit.control_generation
                    and cycle.state is CycleState.RETRY_WAIT):
                cycle = store.transition_cycle(
                    conn, permit=permit, cycle_id=cycle.cycle_id,
                    to_state=CycleState.RECONCILING)
            cycle = _timed_terminal_transition("RECOVER", lambda: self._recover_transition(
                conn, permit=permit, cycle=cycle,
                to_state=CycleState.SUCCEEDED, next_wake_at=None, **common))
            return TickResult(
                action=TickAction.RECOVERED, cycle=cycle, permit=permit,
                reason="read-only recovery reached clean reconciliation")
        if result.disposition is ExecuteDisposition.SUPERSEDED:
            if (cycle.control_generation == permit.control_generation
                    and cycle.state is CycleState.EXECUTING):
                cycle = store.transition_cycle(
                    conn, permit=permit, cycle_id=cycle.cycle_id,
                    to_state=CycleState.RECONCILING)
            cycle = self._recover_transition(
                conn, permit=permit, cycle=cycle,
                to_state=CycleState.SUPERSEDED, next_wake_at=None, **common)
            return TickResult(
                action=TickAction.SUPERSEDED, cycle=cycle, permit=permit,
                reason=(result.failure_detail
                        or "clean recovery cannot execute stale economics"))
        if (cycle.control_generation == permit.control_generation
                and cycle.state is CycleState.RETRY_WAIT):
            cycle = store.transition_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id,
                to_state=CycleState.RECONCILING)
        if result.disposition is ExecuteDisposition.BLOCKED:
            cycle = self._recover_transition(
                conn, permit=permit, cycle=cycle,
                to_state=CycleState.BLOCKED, next_wake_at=None, **common)
            return TickResult(
                action=TickAction.BLOCKED, cycle=cycle, permit=permit,
                reason=result.failure_detail or result.failure_code)
        crossing_cohort_ready = (
            result.disposition is ExecuteDisposition.READY_TO_EXECUTE
            and result.failure_code == "PROTECTED_COHORT_READY"
            and cycle.control_generation == permit.control_generation
            and self._purchase_window_expired(now=now, cycle=cycle))
        from sentinel.execution.market_reservation_record import current_working_receipt
        if (result.failure_code in {"OWNED_MARKET_ORDERS_WORKING", "RESERVED_MARKET_READY"}
                and cycle.control_generation == permit.control_generation
                and result.last_clean_reconciliation_id == result.transport_reconciliation_id
                and cycle.broker in {"alpaca", "alpaca-live"} and current_working_receipt(result.diagnostic, plan_id=cycle.plan_id,
                    observation_id=result.last_clean_reconciliation_id, now=now)
                and now < cycle.execution_close_at + timedelta(minutes=10)
                and (result.disposition is ExecuteDisposition.RECONCILE or (
                    result.disposition is ExecuteDisposition.READY_TO_EXECUTE and
                    self._purchase_window_expired(now=now, cycle=cycle)))):
            deadline = min(self._latest_new_execution_at(cycle), cycle.execution_open_at + timedelta(minutes=10))
            wake = now + timedelta(seconds=self.config.control_poll_seconds)
            if now < deadline - timedelta(minutes=1):
                wake = min(wake, deadline - timedelta(minutes=1))
            cycle = self._recover_transition(conn, permit=permit, cycle=cycle, to_state=CycleState.RETRY_WAIT,
                next_wake_at=min(wake, cycle.execution_close_at + timedelta(minutes=10)),
                last_clean_reconciliation_id=result.last_clean_reconciliation_id,
                failure_code=None, failure_detail=None, diagnostic={**result.diagnostic, "retry_phase": "RECOVER"})
            return TickResult(action=TickAction.WAITING, cycle=cycle, permit=permit,
                              reason="owned market orders await settlement")
        if result.failure_code == "PROTECTED_DAY_ORDERS_WORKING" or crossing_cohort_ready:
            wait = protected_day_wait(
                result.diagnostic.get("protected_day_wait"), now=now,
                plan_id=cycle.plan_id,
                effective_session=cycle.effective_session)
            if wait is not None and wait.deployment == (
                    cycle.deployment_id, cycle.broker,
                    cycle.broker_account_id, cycle.takeover_epoch):
                cycle = self._recover_transition(
                    conn, permit=permit, cycle=cycle,
                    to_state=CycleState.RETRY_WAIT,
                    next_wake_at=min(wait.deadline, now + timedelta(
                        seconds=self.config.control_poll_seconds)),
                    last_clean_reconciliation_id=result.last_clean_reconciliation_id,
                    failure_code=None, failure_detail=None,
                    diagnostic={**dict(result.diagnostic),
                        **({"unsent_actionable_deltas": result.diagnostic.get("actionable_deltas", []),
                            "new_submission_cutoff_expired": True} if crossing_cohort_ready else {}),
                        "retry_phase": "RECOVER"})
                return TickResult(
                    action=TickAction.WAITING, cycle=cycle, permit=permit,
                    reason="positively matched protected DAY orders remain working")
        if result.disposition is ExecuteDisposition.READY_TO_EXECUTE:
            if cycle.control_generation != permit.control_generation:
                cycle = self._recover_transition(
                    conn, permit=permit, cycle=cycle,
                    to_state=CycleState.BLOCKED, next_wake_at=None,
                    failure_code="OLD_GENERATION_EXECUTION_REFUSED",
                    failure_detail=(
                        "read-only adoption cannot re-enter stale execution"),
                    diagnostic=result.diagnostic)
                return TickResult(
                    action=TickAction.BLOCKED, cycle=cycle, permit=permit,
                    reason=cycle.failure_detail)
            cutoff_expired = self._purchase_window_expired(now=now, cycle=cycle)
            reductions_only = (result.reduction_only_continuation
                               and (cutoff_expired or result.reduction_only_required)
                               and self._reduction_window_open(now=now, cycle=cycle))
            if (cutoff_expired or result.reduction_only_required) and not reductions_only:
                if cycle.state is CycleState.EXECUTING:
                    cycle = store.transition_cycle(
                        conn, permit=permit, cycle_id=cycle.cycle_id,
                        to_state=CycleState.RECONCILING)
                cycle = store.transition_cycle(
                    conn, permit=permit, cycle_id=cycle.cycle_id,
                    to_state=CycleState.SUPERSEDED, next_wake_at=None,
                    last_clean_reconciliation_id=
                        result.last_clean_reconciliation_id,
                    failure_code="MAX_EXECUTION_LATENESS_EXCEEDED",
                    failure_detail=(
                        "clean recovery completed outside the certified fresh-"
                        "execution window; stale economics cannot be executed"),
                    diagnostic=result.diagnostic)
                return TickResult(
                    action=TickAction.SUPERSEDED, cycle=cycle, permit=permit,
                    reason=cycle.failure_detail)
            ready_diagnostic = dict(result.diagnostic)
            ready_diagnostic.pop("protected_day_wait", None)
            ready_diagnostic.pop("reduction_only_reconciliation_id", None)
            if reductions_only:
                ready_diagnostic["reduction_only_reconciliation_id"] = result.last_clean_reconciliation_id
            cycle = store.transition_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id,
                to_state=CycleState.RETRY_WAIT,
                next_wake_at=max(now, cycle.execute_at),
                last_clean_reconciliation_id=
                    result.last_clean_reconciliation_id,
                failure_code=(None if result.failure_code in {"PROTECTED_COHORT_READY", "RESERVED_MARKET_READY"} else result.failure_code),
                failure_detail=(None if result.failure_code in {"PROTECTED_COHORT_READY", "RESERVED_MARKET_READY"} else result.failure_detail),
                diagnostic={**ready_diagnostic,
                            "original_execution_deadline_at": self._latest_new_execution_at(cycle).isoformat(),
                            **({"continuation_reason": {"code": result.failure_code,
                                                       "detail": result.failure_detail}}
                               if result.failure_code == "PROTECTED_COHORT_READY" else {}),
                            "retry_phase": "EXECUTE"})
            return TickResult(
                action=TickAction.RECOVERED, cycle=cycle, permit=permit,
                reason=("clean recovery permits reductions during the regular session"
                        if reductions_only else "clean recovery permits a fresh executor boundary"))
        return self._handle_retry_result(
            conn, now=now, cycle=cycle, permit=permit,
            phase="RECOVER", failure_code=result.failure_code,
            failure_detail=(result.failure_detail
                            or "read-only recovery remains incomplete"),
            result_diagnostic=result.diagnostic,
            last_clean_reconciliation_id=result.last_clean_reconciliation_id,
            recovery_transition=True)

    async def _run_prepare(
            self, conn, *, now: datetime, cycle: CycleRecord,
            permit, heartbeat_conn_factory=None, clock=None) -> TickResult:
        try:
            permit = store.require_leader(conn, permit)
            raw = await self._invoke_phase(
                "PREPARE", CycleContext(cycle=cycle, permit=permit),
                permit=permit,
                heartbeat_conn_factory=heartbeat_conn_factory)
            now = self._completed_at(now, clock)
            result = (raw if isinstance(raw, PrepareResult)
                      else PrepareResult.model_validate(raw))
            permit = store.require_leader(conn, permit)
            historical_specs = []
            for missed_session in result.missed_sessions:
                if missed_session >= cycle.decision_session:
                    raise AutomationRefused(
                        "canonical prepare reported a missed session that is "
                        "not older than the current executable decision")
                timing = schedule.for_decision_session(
                    missed_session, self.config)
                historical_specs.append(CycleSpec(
                    decision_session=timing.decision_session,
                    effective_session=timing.effective_session,
                    deployment_id=cycle.deployment_id,
                    broker=cycle.broker,
                    broker_account_id=cycle.broker_account_id,
                    takeover_epoch=cycle.takeover_epoch,
                    control_generation=cycle.control_generation,
                    certificate_sha256=cycle.certificate_sha256,
                    rollout_mode=cycle.rollout_mode,
                    rollout_version=cycle.rollout_version,
                    config_sha256=cycle.config_sha256,
                    decision_close_at=timing.decision_close_at,
                    prepare_at=timing.prepare_at,
                    execution_open_at=timing.execution_open_at,
                    execute_at=timing.execute_at,
                    execution_close_at=timing.execution_close_at,
                    historical_state_only=True,
                ))
            if historical_specs:
                store.ensure_historical_cycles(
                    conn, permit=permit, specs=historical_specs)
            historical_missed = store.mark_historical_missed(
                conn, permit=permit,
                before_session=cycle.decision_session)
            cycle = store.transition_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id,
                to_state=CycleState.PLAN_READY,
                plan_id=result.plan_id, data_version=result.data_version,
                last_clean_reconciliation_id=(str(result.clean_observation_id)
                    if result.clean_observation_id is not None else cycle.last_clean_reconciliation_id),
                publication_fingerprint=result.publication_fingerprint,
                state_fingerprint=result.state_fingerprint,
                plan_fingerprint=result.plan_fingerprint,
                diagnostic=result.diagnostic, next_wake_at=cycle.execute_at,
                failure_code=None, failure_detail=None)
            return TickResult(
                action=TickAction.PREPARED, cycle=cycle, permit=permit,
                reason=(
                    f"canonical catch-up recorded {len(historical_missed)} "
                    "MISSED_STATE_ONLY audit cycles"
                    if historical_missed else None))
        except StaleLeaderRefused:
            raise
        except SupervisorIntegrityFailure:
            raise
        except Exception as exc:                                  # noqa: BLE001
            store.require_leader(conn, permit)
            now = self._completed_at(now, clock)
            return self._handle_callback_failure(
                conn, now=now, cycle=cycle, permit=permit,
                phase="PREPARE", exc=exc)

    async def _run_execute(
            self, conn, *, now: datetime, cycle: CycleRecord,
            permit, heartbeat_conn_factory=None, clock=None) -> TickResult:
        with opening_stage_log.callback_startup("EXECUTE", "cycle_lineage"):
            integrity.validate_cycle_lineage(conn, cycle)
        if now < cycle.execute_at:
            raise AutomationRefused(
                "EXECUTE callback refused before immutable execute_at")
        if self._transport_expired(now=now, cycle=cycle):
            return await self._run_recover(
                conn, now=now, cycle=cycle, permit=permit,
                heartbeat_conn_factory=heartbeat_conn_factory, clock=clock)
        try:
            with opening_stage_log.callback_startup("EXECUTE", "leader_admission"):
                permit = store.require_leader(conn, permit)
            raw = await self._invoke_phase(
                "EXECUTE", CycleContext(cycle=cycle, permit=permit),
                permit=permit,
                heartbeat_conn_factory=heartbeat_conn_factory)
            now = self._completed_at(now, clock)
            result = (raw if isinstance(raw, ExecuteResult)
                      else ExecuteResult.model_validate(raw))
            permit = store.require_leader(conn, permit)
        except StaleLeaderRefused:
            raise
        except SupervisorIntegrityFailure:
            raise
        except Exception as exc:                                  # noqa: BLE001
            store.require_leader(conn, permit)
            now = self._completed_at(now, clock)
            return self._handle_callback_failure(
                conn, now=now, cycle=cycle, permit=permit,
                phase="EXECUTE", exc=exc)

        common = {
            "last_clean_reconciliation_id":
                result.last_clean_reconciliation_id,
            "failure_code": result.failure_code,
            "failure_detail": result.failure_detail,
            "diagnostic": result.diagnostic,
        }
        if result.disposition is ExecuteDisposition.SUCCEEDED:
            cycle = _timed_terminal_transition("EXECUTE", lambda: store.transition_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id,
                to_state=CycleState.SUCCEEDED, next_wake_at=None, **common))
            return TickResult(
                action=TickAction.EXECUTED, cycle=cycle, permit=permit)
        if result.disposition is ExecuteDisposition.RECONCILE:
            cycle = store.transition_cycle(
                conn, permit=permit, cycle_id=cycle.cycle_id,
                to_state=CycleState.RECONCILING,
                next_wake_at=self._retry_at(now, cycle.attempt_count), **common)
            return TickResult(
                action=TickAction.EXECUTED, cycle=cycle, permit=permit,
                reason="executor requires complete re-observation")
        if result.disposition is ExecuteDisposition.RETRY:
            return self._handle_retry_result(
                conn, now=now, cycle=cycle, permit=permit,
                phase="EXECUTE", failure_code=result.failure_code,
                failure_detail=result.failure_detail,
                result_diagnostic=result.diagnostic,
                last_clean_reconciliation_id=
                    result.last_clean_reconciliation_id)
        cycle = store.transition_cycle(
            conn, permit=permit, cycle_id=cycle.cycle_id,
            to_state=CycleState.BLOCKED, next_wake_at=None, **common)
        return TickResult(
            action=TickAction.BLOCKED, cycle=cycle, permit=permit,
            reason=result.failure_detail or result.failure_code)

    def _record_main_progress(
            self, conn, *, permit: LeaderPermit | None, state: str,
            next_wake_at: datetime | None, last_error: str | None = None,
            resuming_released_wait: bool = False
            ) -> LeaderPermit | None:
        """Only a reachable main-loop boundary may preserve idle liveness.

        This cannot acquire leadership. A blocked stage has no independent
        renewal, and an expired, killed or replaced permit is discarded.
        """
        if permit is None or permit.holder_id != self.holder_id:
            if resuming_released_wait and state == TickAction.WAITING.value:
                # The next acquisition publishes its WAITING instance and
                # live lease together. Preserve the original released marker.
                return None
            store.register_instance(
                conn, instance_id=self.holder_id, state=state,
                next_wake_at=next_wake_at, last_error=last_error)
            return None
        try:
            return store.heartbeat_lease(
                conn, permit=permit, lease_seconds=self.config.lease_seconds,
                instance_state=state, next_wake_at=next_wake_at,last_error=last_error)
        except StaleLeaderRefused:
            conn.rollback()
            store.register_instance(
                conn, instance_id=self.holder_id, state=state,
                next_wake_at=next_wake_at, last_error=last_error)
            return None

    async def _wait_without_lease(self, conn, *, active, waiting_cycle, permit, stop, clock):
        now = _utc(clock())
        if waiting_cycle.state is CycleState.SUPERSEDED:
            return False
        if (waiting_cycle.state is CycleState.RETRY_WAIT
                and waiting_cycle.diagnostic.get('callback_failure') == 'SOURCE_DATA_PENDING'):
            # The closing publisher can hold the writer lock across our wake.
            # Renewing the live lease does not require that lock.
            return False
        business_due = active.due
        if waiting_cycle.state is CycleState.WAITING_OPEN:
            business_due = min(business_due, waiting_cycle.execute_at - parked_wait.PREWARM_LEAD)
        if (now < active.last_wall or now + timedelta(seconds=parked_wait.OBSERVATION_SECONDS)
                >= business_due or self._schedule(now) != active.obligation):
            return False
        # A successful authority hook may have rewritten the control row after
        # the canonical tick. Keep this permit until a new tick proves the wait.
        before = parked_wait.observe(conn, permit, now=now,
            maximum_clock_skew_seconds=self.config.maximum_clock_skew_seconds)
        if (before is None or before.cycle_id != active.head.cycle_id
                or before.versions != active.head.versions
                or before.database_at < active.last_database):
            return False
        checked_at = before.authority_checked_at
        if checked_at is None or checked_at > before.database_at:
            return False
        scheduler_interval = min(self.config.heartbeat_seconds, self.config.control_poll_seconds)
        maximum_age = renewal_age(scheduler_interval)
        due = min(business_due, checked_at + maximum_age,
                  before.database_at + timedelta(seconds=parked_wait.MAX_RELEASED_SECONDS))
        if due <= max(now, before.database_at) + timedelta(seconds=parked_wait.OBSERVATION_SECONDS):
            return False
        if self.before_park is not None:
            try:
                if not self.before_park():
                    return False
            except TransientInfrastructureFailure:
                # Keep the original live scheduler path when a read helper
                # cannot be stopped promptly.
                return False
        if stop.is_set():
            return False
        progress_started = time.monotonic()
        released = store.park_lease(conn, permit=permit, due=due,
            authority_checked_at=checked_at, authority_renewal_age=maximum_age)
        if released is None:
            return False

        from sentinel.dependency_availability import database_unavailable
        try:
            listening = parked_wait.listen(conn)
            # The final four fields identify the surrendered lease and must change.
            started = time.monotonic()
            head = parked_wait.observe(conn, released, now=now,
                maximum_clock_skew_seconds=self.config.maximum_clock_skew_seconds)
            if (head is None or head.cycle_id != before.cycle_id
                    or head.versions[:-4] != before.versions[:-4]
                    or head.database_at < before.database_at):
                return True
            observation = parked_wait.ParkedWait.begin(head, now=now, monotonic=started,
                due=due, obligation=active.obligation)
            next_progress = progress_started + parked_wait.PROGRESS_SECONDS
            watching_backup = (waiting_cycle.state is CycleState.RETRY_WAIT
                               and waiting_cycle.failure_code == BackupProofBusy.__name__
                               and self.backup_proof_completed is not None)
            if watching_backup:
                from sentinel.backup_retry import completion_material
                backup_material = completion_material(conn)
                if self._advanced_backup_proof(waiting_cycle, now=now):
                    return True
                backup_recheck_at = time.monotonic() + parked_wait.BACKUP_RECHECK_SECONDS
            while not stop.is_set():
                delay = min(parked_wait.OBSERVATION_SECONDS, (due-_utc(clock())).total_seconds())
                if delay <= 0:
                    break
                await parked_wait.wait_for_change(conn, stop, delay, listening=listening)
                if stop.is_set():
                    break
                observed = _utc(clock())
                if observed >= due:
                    break
                updated = parked_wait.observe(conn, released, now=observed,
                    maximum_clock_skew_seconds=self.config.maximum_clock_skew_seconds,
                    previous=observation.head)
                monotonic_now = time.monotonic()
                observation = observation.advance(head=updated, now=observed,
                    monotonic=monotonic_now, obligation=self._schedule(observed),
                    maximum_clock_skew_seconds=self.config.maximum_clock_skew_seconds,
                    lifetime=parked_wait.MAX_RELEASED_SECONDS)
                if observation is None:
                    break
                if watching_backup:
                    latest = completion_material(conn)
                    if latest is None or backup_material != latest or monotonic_now >= backup_recheck_at:
                        backup_material = latest
                        if self._advanced_backup_proof(waiting_cycle, now=observed):
                            break
                        backup_recheck_at = time.monotonic() + parked_wait.BACKUP_RECHECK_SECONDS
                if monotonic_now >= next_progress:
                    if not store.record_parked_progress(conn, wait=released):
                        break
                    next_progress = monotonic_now + parked_wait.PROGRESS_SECONDS
        except Exception as exc:
            if not database_unavailable(exc):
                raise
        finally:
            if stop.is_set():
                try:
                    store.record_parked_progress(conn, wait=released, stopping=True)
                except Exception as exc:
                    if not database_unavailable(exc):
                        raise
        return True

    async def run(
            self, conn_factory, *, stop, clock,
            sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
            alert_wake: Callable[[Any], Awaitable[datetime | None]
                                 | datetime | None] | None = None,
            control_wake: Callable[[Any], Awaitable[datetime | None]
                                   | datetime | None] | None = None,
            max_ticks: int | None = None,
            park_verified_waits: bool = False,
            release_verified_lease: bool = False) -> int:
        """Persistent bounded-loop primitive with restart-safe wake recompute."""
        ticks = 0
        idle_permit: LeaderPermit | None = None
        idle_until: datetime | None = None
        park_until: datetime | None = None
        parked: parked_wait.ParkedWait | None = None
        proved_cycle: CycleRecord | None = None
        interval = min(self.config.heartbeat_seconds, self.config.control_poll_seconds)
        use_park = (
            park_verified_waits and self.config.paper_debug_window is None
            and alert_wake is None
        )
        self._released_wait_enabled = release_verified_lease and use_park
        handled_terminal = None
        active_generation: int | None = None
        release_after = math.inf
        resuming_released_wait = False
        while not stop.is_set() and (max_ticks is None or ticks < max_ticks):
            try:
                conn = conn_factory()
            except Exception as exc:
                from sentinel.dependency_availability import database_unavailable
                if not database_unavailable(exc):
                    raise
                idle_permit = None
                parked = None
                park_until = None
                await sleep(interval)
                continue
            try:
                now = _utc(clock())
                tick_sample = now
                try:
                    progress_started = time.monotonic()
                    progress_wake = now + timedelta(seconds=interval)
                    if parked is not None and now < parked.due:
                        progress_wake = min(progress_wake, parked.due)
                    idle_permit = self._record_main_progress(
                        conn, permit=idle_permit, state=TickAction.WAITING.value,
                        next_wake_at=progress_wake, resuming_released_wait=resuming_released_wait)
                    idle_pulse = ((idle_permit, idle_until, progress_started)
                        if idle_permit is not None and idle_until is not None else None)
                    head = None
                    obligation = None
                    sampled_at = now
                    if (use_park and idle_permit is not None
                            and park_until is not None and now < park_until):
                        head = parked_wait.observe(conn, idle_permit, now=now,
                            maximum_clock_skew_seconds=self.config.maximum_clock_skew_seconds)
                        sampled_at = _utc(clock())
                        if sampled_at < now:
                            head = None
                        elif head is not None:
                            obligation = self._schedule(sampled_at)
                    if parked is not None:
                        parked = parked.advance(
                            head=head, now=sampled_at, monotonic=time.monotonic(),
                            obligation=obligation,
                            maximum_clock_skew_seconds=self.config.maximum_clock_skew_seconds)
                    in_park = parked is not None
                    if in_park:
                        result = TickResult(action=TickAction.WAITING, permit=idle_permit)
                    else:
                        parked = None
                        proved_cycle = self._canonical_waiting_cycle = None
                        if head is not None:
                            # Enroll from the ordinary lineage path bracketed
                            # by this scheduler observation's own snapshots.
                            self._idle_cycle_proof = None
                        result = await self.tick(
                            conn, now=now, heartbeat_conn_factory=conn_factory,
                            clock=clock, _idle_pulse=idle_pulse)
                        if use_park:
                            observed_at = _utc(clock())
                            park_until = parked_wait.eligible_until(result, now=observed_at,
                                allow_planless=release_verified_lease)
                            if (head is not None and park_until is not None
                                    and result.cycle is not None and result.permit is not None
                                    and result.cycle.cycle_id == head.cycle_id
                                    and observed_at >= sampled_at
                                    and obligation is not None
                                    and obligation == self._schedule(observed_at)):
                                after = parked_wait.observe_after_tick(conn_factory, conn,
                                    result.permit, now=observed_at,
                                    maximum_clock_skew_seconds=self.config.maximum_clock_skew_seconds)
                                finished_at = _utc(clock())
                                if finished_at >= observed_at:
                                    candidate = parked_wait.ParkedWait.begin(head, now=now,
                                        monotonic=progress_started, due=park_until,
                                        obligation=obligation)
                                    parked = candidate.advance(head=after, now=finished_at,
                                        monotonic=time.monotonic(), obligation=self._schedule(finished_at),
                                        maximum_clock_skew_seconds=self.config.maximum_clock_skew_seconds)
                                    if parked is not None:
                                        proved_cycle = self._canonical_waiting_cycle = result.cycle
                except BaseException as exc:                    # noqa: BLE001
                    if self.notify is not None:
                        await _resolve(self.notify(conn, exc))
                    store.register_instance(
                        conn, instance_id=self.holder_id,
                        state="FAILED", next_wake_at=None,
                        last_error=f"{type(exc).__name__}: {exc}"[:4000])
                    raise
                if result.permit is not None:
                    idle_permit = result.permit
                    resuming_released_wait = False
                    if idle_permit.control_generation != active_generation:
                        active_generation = idle_permit.control_generation
                        release_after = time.monotonic() + parked_wait.STARTUP_ACTIVE_SECONDS
                if not in_park:
                    idle_until = None
                    if result.action is TickAction.WAITING and result.cycle is not None:
                        if result.cycle.state is CycleState.WAITING_OPEN:
                            idle_until = result.cycle.execute_at
                        elif result.cycle.state.terminal:
                            idle_until = result.cycle.execution_close_at
                ticks += 1
                if (self.terminal is not None and result.cycle is not None
                        and result.cycle.state in {
                            CycleState.SUCCEEDED,
                            CycleState.MISSED_STATE_ONLY,
                            CycleState.SUPERSEDED,
                            CycleState.BLOCKED,
                        }):
                    cycle = result.cycle
                    terminal = (cycle.cycle_id, cycle.state, cycle.updated_at)
                    if terminal != handled_terminal:
                        await _resolve(self.terminal(conn, result))
                        handled_terminal = terminal
                if (self.notify is not None
                        and (result.action in {
                            TickAction.BLOCKED,
                            TickAction.RETRY_SCHEDULED,
                            TickAction.SUPERSEDED,
                        } or (result.cycle is not None
                              and result.cycle.state
                              is CycleState.RECONCILING)
                            or (result.cycle is not None
                                and result.permit is not None
                                and result.cycle.control_generation
                                != result.permit.control_generation)
                            or (result.reason is not None
                                and ("MISSED_STATE_ONLY" in result.reason
                                     or result.reason.startswith(
                                         "automation emergency kill was "
                                         "explicitly engaged"))))):
                    await _resolve(self.notify(conn, result))
                now = _utc(clock())
                wake_candidates = [
                    now + timedelta(seconds=self.config.heartbeat_seconds),
                    now + timedelta(seconds=self.config.control_poll_seconds),
                ]
                if in_park:
                    wake_candidates.append(progress_wake)
                if result.cycle is not None:
                    for instant in (
                            result.cycle.next_wake_at,
                            result.cycle.prepare_at,
                            result.cycle.execute_at,
                            self._latest_new_execution_at(result.cycle),
                            result.cycle.execution_close_at):
                        if instant is not None and (instant > now or (
                                result.action in {TickAction.WAITING, TickAction.RETRY_SCHEDULED}
                                and tick_sample < instant <= now)):
                            wake_candidates.append(max(now, instant))
                for hook in (alert_wake, control_wake):
                    if hook is None:
                        continue
                    if not in_park or time.monotonic() - progress_started >= interval:
                        idle_permit = self._record_main_progress(
                            conn, permit=idle_permit, state=result.action.value,
                            next_wake_at=min(wake_candidates),
                            resuming_released_wait=resuming_released_wait,
                            last_error=result.reason if result.action in {
                                TickAction.BLOCKED, TickAction.RETRY_SCHEDULED} else None)
                    candidate = await _resolve(hook(conn))
                    if candidate is not None:
                        wake_candidates.append(_utc(candidate))
                wake = min(wake_candidates)
                if (not in_park or wake != progress_wake
                        or time.monotonic() - progress_started >= interval):
                    progress_state = result.action.value
                    if (resuming_released_wait and result.permit is None
                            and result.action is TickAction.WAITING):
                        # A completed tick proves worker progress, never ownership.
                        progress_state = "STANDBY"
                    idle_permit = self._record_main_progress(
                        conn, permit=idle_permit,
                        state=progress_state, next_wake_at=wake,
                        resuming_released_wait=resuming_released_wait,
                        last_error=result.reason
                        if result.action in {
                            TickAction.BLOCKED, TickAction.RETRY_SCHEDULED} else None)
                if (release_verified_lease and progress_started >= release_after
                        and parked is not None and proved_cycle is not None
                        and idle_permit is not None and not stop.is_set()
                        and (max_ticks is None or ticks < max_ticks)
                        and await self._wait_without_lease(conn, active=parked,
                            waiting_cycle=proved_cycle, permit=idle_permit, stop=stop, clock=clock)):
                    resuming_released_wait = True
                    idle_permit = parked = park_until = idle_until = None
                    proved_cycle = self._canonical_waiting_cycle = None
                    self._idle_cycle_proof = None
                    wake = _utc(clock())
            finally:
                conn.close()
            if stop.is_set() or (max_ticks is not None and ticks >= max_ticks):
                break
            sleep_at = _utc(clock())
            delay = max(0.0, (wake - sleep_at).total_seconds())
            if use_park:
                if sleep_at < now:
                    parked = None
                    park_until = idle_until = None
                    delay = 0
                else:
                    delay = min(delay, interval)
            await sleep(delay)
        return ticks


__all__ = [
    "AutomationService", "ExecuteCallable", "PrepareCallable",
    "RecoverCallable", "RefreshCallable", "NotifyCallable",
]
