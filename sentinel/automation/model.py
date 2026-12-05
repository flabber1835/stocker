"""Typed durable state for Sentinel's broker-independent automation core.

These models deliberately contain orchestration identity and lifecycle only.
Plan economics remain in the canonical execution plan and command journal.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any, Literal, Mapping

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator
from sentinel.backup_guard import BackupProofBusyReason


class AutomationRefused(RuntimeError):
    """Automation cannot safely perform the requested operation."""


class MissingAutomationState(AutomationRefused):
    """A required singleton row is absent from an existing schema."""


class StaleLeaderRefused(AutomationRefused):
    """The caller no longer owns the current live fencing token."""


class TransientInfrastructureFailure(AutomationRefused):
    """An explicitly classified temporary dependency failure."""

    def __init__(self, detail, *, retry_after_seconds=0):
        super().__init__(detail)
        self.retry_after_seconds = float(retry_after_seconds)
        if not math.isfinite(self.retry_after_seconds) or self.retry_after_seconds < 0:
            raise ValueError("retry delay must be finite and nonnegative")


class SourceDataPending(TransientInfrastructureFailure):
    """A source join or coverage proof is waiting for a coherent observation."""


class RefreshPublicationPinUnavailable(TransientInfrastructureFailure):
    """An operational close refresh could not acquire its publication read pin."""


class PreflightPublicationPinUnavailable(TransientInfrastructureFailure):
    """A planless preflight could not acquire its native corpus reader pin."""

    def __init__(self, detail, *, publisher_deadline_at=None):
        super().__init__(detail)
        if publisher_deadline_at is not None and (
                not isinstance(publisher_deadline_at, datetime)
                or publisher_deadline_at.utcoffset() is None):
            raise ValueError('publisher deadline must be an aware datetime')
        self.publisher_deadline_at = publisher_deadline_at


class BackupProofBusy(TransientInfrastructureFailure):
    """A strict backup proof owner refused admission during its work."""

    failure_domain = "BACKUP"

    def __init__(self, detail, *, reason):
        super().__init__(detail)
        self.reason = BackupProofBusyReason(reason)

class ExecutionEntryBackupBusy(BackupProofBusy):
    """PAPER gateway entry failed before creating a command or calling a broker."""


class CorporateActionPending(TransientInfrastructureFailure):
    """A scoped reconciliation wait uses its bounded preflight policy."""


class NativeFeePostingWait(TransientInfrastructureFailure):
    """The settled PAPER account still reports its exact pre-fee cash."""


class NativeCashAmountWait(TransientInfrastructureFailure):
    """The qualified PAPER activity stream omitted a cash event's amount."""


class ClosingDataPending(SourceDataPending):
    """Only the current closing frontier is awaiting its dedicated publisher."""

    def __init__(self, detail, *, retry_after_seconds=0, publisher_deadline_at=None,
                 worker_deadline_at=None, recheck_at=None):
        super().__init__(detail, retry_after_seconds=retry_after_seconds)
        if publisher_deadline_at is not None and (
                not isinstance(publisher_deadline_at, datetime)
                or publisher_deadline_at.utcoffset() is None):
            raise ValueError('publisher deadline must be an aware datetime')
        self.publisher_deadline_at = publisher_deadline_at
        if worker_deadline_at is not None and (
                not isinstance(worker_deadline_at, datetime)
                or worker_deadline_at.utcoffset() is None):
            raise ValueError('worker deadline must be an aware datetime')
        self.worker_deadline_at = worker_deadline_at
        if recheck_at is not None and (
                not isinstance(recheck_at, datetime) or recheck_at.utcoffset() is None):
            raise ValueError('closing recheck must be an aware datetime')
        self.recheck_at = recheck_at


class PermanentOperationalRefusal(AutomationRefused):
    """An expected operational refusal that requires durable blocking."""


class DataIntegrityFailure(PermanentOperationalRefusal):
    """Evidence is missing, contradictory, or malformed."""


class HumanInterventionRequired(PermanentOperationalRefusal):
    """A safe continuation requires an explicit operator action."""


class SoftwareDefect(PermanentOperationalRefusal):
    """An unexpected programming or invariant failure."""


class SupervisorIntegrityFailure(SoftwareDefect):
    """The worker supervisor can no longer prove its process boundaries."""


class CallbackDeadlineExceeded(SoftwareDefect):
    """A callback exceeded its certified liveness boundary."""


class NonRetryableCallbackRefused(PermanentOperationalRefusal):
    """An injected authority or integrity boundary requires an operator."""


class InvalidCycleTransition(AutomationRefused):
    """A cycle transition is not part of the durable state machine."""


class ImmutableCycleChanged(AutomationRefused):
    """One deterministic cycle id was presented with different identity."""


class ProspectiveReplacementRefused(ImmutableCycleChanged):
    """A new generation cannot safely replace this prospective obligation."""


class ImmutableAlertChanged(AutomationRefused):
    """One alert idempotency key was presented with different content."""


class _FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PaperDebugWindow(_FrozenModel):
    """One explicitly selected PAPER session; never a clock override."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_id: Literal["PAPER_DEBUG_WINDOW_V1"] = Field(
        default="PAPER_DEBUG_WINDOW_V1", alias="schema")
    effective_session: date
    not_before: AwareDatetime
    not_after: AwareDatetime

    @model_validator(mode="after")
    def _regular_session(self):
        from sentinel.feed import calendar
        opened, closed = calendar.session_window(self.effective_session)
        if (not opened <= self.not_before < self.not_after <= closed
                or self.not_after - self.not_before > timedelta(minutes=30)
                or self.not_before.microsecond or self.not_after.microsecond):
            raise ValueError("PAPER debug window must fit within 30 actual regular-session minutes at whole seconds")
        return self

    @classmethod
    def from_env(cls, env=None):
        import os
        source = os.environ if env is None else env
        raw = str(source.get("SENTINEL_PAPER_DEBUG_WINDOW", "")).strip()
        if not raw:
            return None
        if (source.get("SENTINEL_PAPER_BUY_POLICY", "").strip() != "PROTECTED_LIMIT_DAY_V1"
                or source.get("SENTINEL_PAPER_BUY_CAP_BPS", "").strip() != "100"):
            raise ValueError("PAPER debug window requires protected DAY BUY cap of exactly 100 basis points")
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("PAPER debug window has duplicate JSON keys")
                result[key] = value
            return result
        value = json.loads(raw, object_pairs_hook=unique)
        if (not isinstance(value, dict) or set(value) != {
                "schema", "effective_session", "not_before", "not_after"}
                or any(type(item) is not str for item in value.values())):
            raise ValueError("PAPER debug window requires the exact typed JSON document")
        return cls.model_validate(value)


class AutomationConfig(_FrozenModel):
    """Versioned scheduling and safety policy included in activation identity.

    Timing concepts that have distinct safety/economic meanings intentionally
    have distinct fields. In particular, retry backoff, callback liveness,
    schedule delay, maximum fresh-execution lateness, and clock trust are not
    aliases for one another. Every field participates in ``fingerprint`` and
    therefore cannot change under an already-activated signed configuration.
    """

    schema_version: int = Field(default=1, ge=1)
    publication_timing_policy: str = Field(
        default=(
            "ALPACA_OPENFIGI_VALIDATED_CLOSED_SESSION_V2"),
        pattern=(
            r"^ALPACA_OPENFIGI_VALIDATED_CLOSED_SESSION_V2$"))
    # Retained in the v1 identity for compatibility with already persisted
    # configuration rows. Scheduling no longer derives source finality from a
    # close-relative delay; publication_timing_policy is authoritative.
    publication_delay_seconds: int = Field(default=900, ge=0)
    execution_delay_seconds: int = Field(default=60, ge=0)
    paper_debug_window: PaperDebugWindow | None = None
    market_buy_policy_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    maximum_execution_lateness_seconds: int = Field(default=540, ge=0)
    lease_seconds: int = Field(default=45, ge=3)
    heartbeat_seconds: int = Field(default=10, ge=1)
    callback_deadline_seconds: int = Field(default=900, ge=1)
    maximum_clock_skew_seconds: int = Field(default=5, ge=1)
    control_poll_seconds: int = Field(default=10, ge=1)
    retry_base_seconds: int = Field(default=30, ge=1)
    retry_max_seconds: int = Field(default=900, ge=1)
    alert_claim_seconds: int = Field(default=60, ge=3)
    alert_max_attempts: int = Field(default=8, ge=1)
    refresh_max_attempts: int = Field(default=8, ge=1)
    preflight_recover_max_attempts: int = Field(default=8, ge=1)
    prepare_max_attempts: int = Field(default=8, ge=1)
    execute_max_attempts: int = Field(default=8, ge=1)
    recover_max_attempts: int = Field(default=8, ge=1)

    @model_validator(mode="after")
    def _coherent_intervals(self) -> "AutomationConfig":
        if self.paper_debug_window is not None and self.market_buy_policy_sha256 is not None:
            raise ValueError("market BUY policy requires the regular opening window")
        if self.heartbeat_seconds >= self.lease_seconds:
            raise ValueError("heartbeat_seconds must be less than lease_seconds")
        if self.retry_base_seconds > self.retry_max_seconds:
            raise ValueError(
                "retry_base_seconds must not exceed retry_max_seconds")
        if self.callback_deadline_seconds < self.heartbeat_seconds:
            raise ValueError(
                "callback_deadline_seconds must not be shorter than the "
                "heartbeat interval")
        return self

    @property
    def fingerprint(self) -> str:
        payload = json.dumps(
            self.model_dump(mode="json", exclude_none=True), sort_keys=True,
            separators=(",", ":"), ensure_ascii=True).encode("ascii")
        return hashlib.sha256(payload).hexdigest()


    def debug_window_for(self, cycle):
        window = self.paper_debug_window
        if (window is not None and cycle.config_sha256 == self.fingerprint
                and cycle.effective_session == window.effective_session
                and cycle.execute_at == window.not_before
                and cycle.execution_open_at <= window.not_before
                and window.not_after <= cycle.execution_close_at):
            return window
        return None


class ControlBinding(_FrozenModel):
    deployment_id: str = Field(min_length=1)
    broker: str = Field(min_length=1)
    broker_account_id: str = Field(min_length=1)
    takeover_epoch: int = Field(ge=1)
    certificate_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    rollout_mode: str = Field(min_length=1)
    rollout_version: int = Field(ge=1)
    config_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class AutomationControl(_FrozenModel):
    enabled: bool
    generation: int = Field(ge=1)
    kill_switch_engaged: bool
    deployment_id: str | None = None
    broker: str | None = None
    broker_account_id: str | None = None
    takeover_epoch: int | None = None
    certificate_sha256: str | None = None
    rollout_mode: str | None = None
    rollout_version: int | None = None
    config_sha256: str | None = None
    authority_verdict: str | None = Field(
        default=None, pattern=r"^(PASS|FAIL)$")
    authority_detail: str | None = None
    authority_checked_at: datetime | None = None
    enabled_at: datetime | None = None
    disabled_at: datetime | None = None
    updated_at: datetime

    @property
    def binding(self) -> ControlBinding | None:
        values = {
            "deployment_id": self.deployment_id,
            "broker": self.broker,
            "broker_account_id": self.broker_account_id,
            "takeover_epoch": self.takeover_epoch,
            "certificate_sha256": self.certificate_sha256,
            "rollout_mode": self.rollout_mode,
            "rollout_version": self.rollout_version,
            "config_sha256": self.config_sha256,
        }
        if any(value is None for value in values.values()):
            return None
        return ControlBinding.model_validate(values)


class LeaderPermit(_FrozenModel):
    holder_id: str = Field(min_length=1)
    fence_token: int = Field(ge=1)
    control_generation: int = Field(ge=1)
    acquired_at: datetime
    expires_at: datetime


class SessionSchedule(_FrozenModel):
    decision_session: date
    effective_session: date
    decision_close_at: datetime
    prepare_at: datetime
    execution_open_at: datetime
    execute_at: datetime
    execution_close_at: datetime

    @model_validator(mode="after")
    def _ordered(self) -> "SessionSchedule":
        instants = (
            self.decision_close_at, self.prepare_at,
            self.execution_open_at, self.execute_at,
            self.execution_close_at,
        )
        if any(value.tzinfo is None for value in instants):
            raise ValueError("schedule instants must be timezone-aware")
        if self.prepare_at < self.decision_close_at:
            raise ValueError("prepare_at precedes the decision close")
        if self.prepare_at >= self.execution_open_at:
            raise ValueError(
                "prepare_at must precede the effective-session open")
        if self.execute_at < self.execution_open_at:
            raise ValueError("execute_at precedes the effective-session open")
        if self.execute_at >= self.execution_close_at:
            raise ValueError("execute_at is not inside the execution session")
        return self


class CycleState(str, Enum):
    DISCOVERED = "DISCOVERED"
    REFRESHING_DATA = "REFRESHING_DATA"
    PREPARING = "PREPARING"
    PLAN_READY = "PLAN_READY"
    WAITING_OPEN = "WAITING_OPEN"
    EXECUTING = "EXECUTING"
    RECONCILING = "RECONCILING"
    RETRY_WAIT = "RETRY_WAIT"
    SUCCEEDED = "SUCCEEDED"
    MISSED_STATE_ONLY = "MISSED_STATE_ONLY"
    SUPERSEDED = "SUPERSEDED"
    BLOCKED = "BLOCKED"

    @property
    def terminal(self) -> bool:
        return self in {
            CycleState.SUCCEEDED,
            CycleState.MISSED_STATE_ONLY,
            CycleState.SUPERSEDED,
            CycleState.BLOCKED,
        }


class CycleSpec(_FrozenModel):
    """Immutable identity stamped on one deterministic daily obligation."""

    decision_session: date
    effective_session: date
    deployment_id: str = Field(min_length=1)
    broker: str = Field(min_length=1)
    broker_account_id: str = Field(min_length=1)
    takeover_epoch: int = Field(ge=1)
    control_generation: int = Field(ge=1)
    certificate_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    rollout_mode: str = Field(min_length=1)
    rollout_version: int = Field(ge=1)
    config_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision_close_at: datetime
    prepare_at: datetime
    execution_open_at: datetime
    execute_at: datetime
    execution_close_at: datetime
    historical_state_only: bool = False

    @model_validator(mode="after")
    def _ordered_identity(self) -> "CycleSpec":
        if self.effective_session <= self.decision_session:
            raise ValueError(
                "effective_session must follow decision_session")
        instants = (
            self.decision_close_at, self.prepare_at,
            self.execution_open_at, self.execute_at,
            self.execution_close_at,
        )
        if any(value.tzinfo is None for value in instants):
            raise ValueError("cycle schedule instants must be timezone-aware")
        if not (self.decision_close_at <= self.prepare_at
                < self.execution_open_at <= self.execute_at
                < self.execution_close_at):
            raise ValueError("cycle schedule instants are out of order")
        return self

    @property
    def cycle_id(self) -> str:
        identity = {
            "schema": "sentinel.automation_cycle/1",
            "deployment_id": self.deployment_id,
            "broker": self.broker,
            "broker_account_id": self.broker_account_id,
            "takeover_epoch": self.takeover_epoch,
            "decision_session": self.decision_session.isoformat(),
        }
        encoded = json.dumps(
            identity, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True).encode("ascii")
        return hashlib.sha256(encoded).hexdigest()

    @property
    def generation_cycle_id(self) -> str:
        """A fresh prospective obligation; the original v1 id stays intact."""
        identity = {
            "schema": "sentinel.automation_cycle/2",
            "daily_cycle_id": self.cycle_id,
            "control_generation": self.control_generation,
        }
        encoded = json.dumps(identity, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=True).encode("ascii")
        return hashlib.sha256(encoded).hexdigest()


class CycleRecord(_FrozenModel):
    cycle_id: str
    state: CycleState
    decision_session: date
    effective_session: date
    deployment_id: str
    broker: str
    broker_account_id: str
    takeover_epoch: int
    control_generation: int
    certificate_sha256: str
    rollout_mode: str
    rollout_version: int
    config_sha256: str
    decision_close_at: datetime
    prepare_at: datetime
    execution_open_at: datetime
    execute_at: datetime
    execution_close_at: datetime
    historical_state_only: bool
    plan_id: str | None = None
    data_version: str | None = None
    publication_fingerprint: str | None = None
    state_fingerprint: str | None = None
    plan_fingerprint: str | None = None
    last_clean_reconciliation_id: str | None = None
    attempt_count: int = Field(ge=0)
    next_wake_at: datetime | None = None
    last_fence_token: int | None = None
    failure_code: str | None = None
    failure_detail: str | None = None
    diagnostic: Mapping[str, Any]
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None


class CancellationAuthority:
    """Revocable authority carried through thread and process boundaries."""

    def __init__(self) -> None:
        self._cancelled = threading.Event()
        self._process_cancelled: Any | None = None
        self._reason = ""

    @property
    def cancelled(self) -> bool:
        return (
            self._cancelled.is_set()
            or self._process_cancelled is not None
            and self._process_cancelled.is_set()
        )

    @property
    def reason(self) -> str:
        return self._reason

    def cancel(self, reason: str) -> None:
        self._reason = str(reason)
        self._cancelled.set()
        if self._process_cancelled is not None:
            self._process_cancelled.set()

    def bind_process_event(self, event: Any) -> None:
        """Attach the supervisor-owned process-shared revocation primitive."""
        if self._process_cancelled is not None:
            raise RuntimeError("callback cancellation already has a process event")
        self._process_cancelled = event
        if self._cancelled.is_set():
            event.set()

    def require_active(self) -> None:
        if self.cancelled:
            raise StaleLeaderRefused(
                self.reason or "callback authority has been cancelled")


class CycleContext(_FrozenModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, arbitrary_types_allowed=True)

    cycle: CycleRecord
    permit: LeaderPermit
    cancellation: CancellationAuthority = Field(
        default_factory=CancellationAuthority)

    def require_active(self) -> None:
        self.cancellation.require_active()


class PrepareResult(_FrozenModel):
    plan_id: str = Field(min_length=1)
    clean_observation_id: StrictInt | None = Field(default=None, gt=0)
    data_version: str | None = None
    publication_fingerprint: str | None = None
    state_fingerprint: str | None = None
    plan_fingerprint: str | None = None
    missed_sessions: tuple[date, ...] = ()
    diagnostic: Mapping[str, Any] = Field(default_factory=dict)


class RefreshResult(_FrozenModel):
    """Identity of canonical publication refresh (or restart recognition)."""

    already_published: bool = False
    data_version: str | None = None
    publication_fingerprint: str | None = None
    diagnostic: Mapping[str, Any] = Field(default_factory=dict)


class ExecuteDisposition(str, Enum):
    SUCCEEDED = "SUCCEEDED"
    READY_TO_PREPARE = "READY_TO_PREPARE"
    READY_TO_EXECUTE = "READY_TO_EXECUTE"
    RECONCILE = "RECONCILE"
    RETRY = "RETRY"
    SUPERSEDED = "SUPERSEDED"
    BLOCKED = "BLOCKED"


class ProtectedDayOrder(_FrozenModel):
    """Positive resting-order evidence, never a transport capability."""

    client_key: str = Field(min_length=1)
    broker_order_id: str = Field(min_length=1)
    security_id: str = Field(min_length=1)
    side: Literal["BUY"]
    state: Literal["ACKNOWLEDGED", "PARTIALLY_FILLED"]
    remaining_quantity: Decimal = Field(gt=0, allow_inf_nan=False)
    limit_price: Decimal = Field(gt=0, allow_inf_nan=False)
    order_terms: dict

    @field_validator("remaining_quantity", "limit_price", mode="before")
    @classmethod
    def exact_decimal(cls, value):
        if not isinstance(value, (str, Decimal)):
            raise ValueError("resting order economics require exact decimals")
        return value

    @model_validator(mode="after")
    def protected_terms(self):
        from sentinel.execution.contract import OrderTerms, Side
        terms = OrderTerms.from_dict(self.order_terms)
        terms.require_owned_submission(Side.BUY)
        if (terms.order_type != "limit" or terms.time_in_force != "day"
                or terms.limit_price != self.limit_price):
            raise ValueError("resting wait requires exact protected DAY terms")
        return self


class ProtectedDayWait(_FrozenModel):
    """A bounded observation obligation proved by the execution membrane."""

    schema_version: Literal["sentinel.protected-day-wait/1"] = Field(alias="schema")
    plan_id: str = Field(min_length=1)
    effective_session: date
    observation_id: StrictInt = Field(gt=0)
    observed_at: AwareDatetime
    deadline: AwareDatetime
    deployment: tuple[str, str, str, StrictInt]
    basis_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    projection_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    policy_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    commands: tuple[ProtectedDayOrder, ...] = Field(min_length=1)
    reserved_cash: Decimal = Field(gt=0, allow_inf_nan=False)

    @field_validator("reserved_cash", mode="before")
    @classmethod
    def exact_decimal(cls, value):
        return ProtectedDayOrder.exact_decimal(value)

    @model_validator(mode="after")
    def fixed_observation_boundary(self):
        from sentinel.feed import calendar
        from zoneinfo import ZoneInfo
        _, closed = calendar.session_window(self.effective_session)
        if self.deadline != closed + timedelta(minutes=10):
            raise ValueError("resting wait must preserve its fixed close deadline")
        if self.observed_at.astimezone(ZoneInfo(calendar.EXCHANGE_TZ)).date() != self.effective_session:
            raise ValueError("resting wait observation belongs to another session")
        if self.observed_at >= self.deadline:
            raise ValueError("resting wait observation is beyond its deadline")
        if (len({order.client_key for order in self.commands}) != len(self.commands)
                or len({order.broker_order_id for order in self.commands}) != len(self.commands)):
            raise ValueError("resting wait contains duplicate order identities")
        if self.reserved_cash != sum((order.remaining_quantity * order.limit_price
                                      for order in self.commands), Decimal(0)):
            raise ValueError("resting wait reservation disagrees with exact orders")
        return self


def protected_day_wait(value, *, now: datetime, plan_id: str | None = None,
                       effective_session: date | str | None = None) -> ProtectedDayWait | None:
    """Read positive current evidence; malformed/stale evidence earns no wait."""
    try:
        wait = value if isinstance(value, ProtectedDayWait) else ProtectedDayWait.model_validate(value)
        if (now.tzinfo is None or not timedelta(0) <= now - wait.observed_at <= timedelta(minutes=10)
                or now >= wait.deadline or (plan_id is not None and wait.plan_id != plan_id)
                or (effective_session is not None and str(wait.effective_session) != str(effective_session))):
            return None
        return wait
    except (ValueError, TypeError, ArithmeticError):
        return None


class ExecuteResult(_FrozenModel):
    disposition: ExecuteDisposition
    last_clean_reconciliation_id: str | None = None
    transport_reconciliation_id: str | None = None
    failure_code: str | None = None
    failure_detail: str | None = None
    diagnostic: Mapping[str, Any] = Field(default_factory=dict)
    reduction_only_continuation: bool = False
    reduction_only_required: bool = False

    @model_validator(mode="after")
    def _conclusive_result_has_reconciliation(self) -> "ExecuteResult":
        if self.reduction_only_required and not self.reduction_only_continuation:
            raise ValueError("required reduction scope must have recovery authorization")
        if (self.reduction_only_continuation
                and (self.disposition is not ExecuteDisposition.READY_TO_EXECUTE
                     or not self.last_clean_reconciliation_id
                     or self.last_clean_reconciliation_id != self.transport_reconciliation_id)):
            raise ValueError("reduction continuation requires exact clean recovery evidence")
        if self.disposition is ExecuteDisposition.READY_TO_PREPARE:
            restrictions = self.diagnostic.get("restricted_securities")
            if (not self.transport_reconciliation_id
                    or self.last_clean_reconciliation_id is not None
                    or not isinstance(restrictions, Mapping)
                    or not restrictions):
                raise ValueError(
                    "READY_TO_PREPARE requires restricted transport evidence "
                    "without a clean reconciliation identity")
        if (
            self.disposition in {
                ExecuteDisposition.SUCCEEDED,
                ExecuteDisposition.READY_TO_EXECUTE,
                ExecuteDisposition.SUPERSEDED,
            }
            and not self.last_clean_reconciliation_id
            and not (
                self.disposition in {
                    ExecuteDisposition.READY_TO_EXECUTE,
                    ExecuteDisposition.SUPERSEDED,
                } and self.transport_reconciliation_id)
        ):
            raise ValueError(
                f"{self.disposition.value} requires a clean reconciliation "
                "identity")
        return self


def reduction_continuation_observation(cycle: CycleRecord) -> str | None:
    """The exact recovery observation selected for the durable sell-only handoff."""
    observation_id = cycle.diagnostic.get("reduction_only_reconciliation_id")
    if (cycle.broker in {"alpaca", "alpaca-live"} and cycle.plan_id and cycle.plan_fingerprint
            and cycle.diagnostic.get("retry_phase") == "EXECUTE"
            and isinstance(observation_id, str) and observation_id
            and observation_id == cycle.last_clean_reconciliation_id):
        return observation_id
    return None


class AlertState(str, Enum):
    PENDING = "PENDING"
    DELIVERING = "DELIVERING"
    DELIVERED = "DELIVERED"
    DEAD_LETTER = "DEAD_LETTER"


class AckState(str, Enum):
    UNACKNOWLEDGED = "UNACKNOWLEDGED"
    ACKNOWLEDGED = "ACKNOWLEDGED"


class AlertRecord(_FrozenModel):
    alert_id: str
    idempotency_key: str
    schema_version: int
    event_type: str
    severity: str
    payload: Mapping[str, Any]
    state: AlertState
    attempt_count: int
    max_attempts: int
    next_attempt_at: datetime
    delivery_holder: str | None = None
    delivery_expires_at: datetime | None = None
    last_error: str | None = None
    ack_state: AckState
    acknowledged_by: str | None = None
    acknowledged_at: datetime | None = None
    acknowledgement: str | None = None
    created_at: datetime
    updated_at: datetime
    delivered_at: datetime | None = None


class DispatchResult(_FrozenModel):
    alert: AlertRecord | None
    delivered: bool = False
    newly_delivered: bool = False
    skipped: bool = False
    dead_lettered: bool = False
    error: str | None = None


class TickAction(str, Enum):
    INERT = "INERT"
    WAITING = "WAITING"
    RECOVERED = "RECOVERED"
    REFRESHED = "REFRESHED"
    PREPARED = "PREPARED"
    EXECUTED = "EXECUTED"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    BLOCKED = "BLOCKED"
    SUPERSEDED = "SUPERSEDED"


class TickResult(_FrozenModel):
    action: TickAction
    cycle: CycleRecord | None = None
    permit: LeaderPermit | None = None
    reason: str | None = None


__all__ = [
    "AckState", "AlertRecord", "AlertState", "AutomationConfig",
    "AutomationControl", "AutomationRefused", "ControlBinding",
    "CycleContext", "CycleRecord", "CycleSpec", "CycleState",
    "DispatchResult", "ExecuteDisposition", "ExecuteResult",
    "ImmutableAlertChanged", "ImmutableCycleChanged",
    "InvalidCycleTransition", "LeaderPermit", "MissingAutomationState",
    "CallbackDeadlineExceeded", "CancellationAuthority", "DataIntegrityFailure",
    "HumanInterventionRequired", "NonRetryableCallbackRefused",
    "PermanentOperationalRefusal", "PrepareResult", "RefreshResult",
    "SessionSchedule", "SoftwareDefect", "SupervisorIntegrityFailure",
    "TransientInfrastructureFailure", "CorporateActionPending", "NativeFeePostingWait", "NativeCashAmountWait",
    "StaleLeaderRefused", "TickAction", "TickResult",
]
