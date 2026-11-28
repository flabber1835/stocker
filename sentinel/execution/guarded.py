"""One authority-checking membrane around every execution-broker operation.

The grants identify *who may ask* and the callbacks decide whether that grant
is still current.  Neither grant contains target quantities, prices, weights,
nor any other plan economics; those remain exclusively in the canonical durable
execution plan and command journal.

Callbacks are deliberately invoked for every operation rather than being
reduced to a cached ``authorized`` bit.  The production callbacks open their
own fresh authority view, so revocation, a kill switch, or loss of a fencing
lease can take effect between two broker calls.  In particular,
``before_mutation`` returns immediately into the wrapped ``submit``/``cancel``
call with no intervening await.
"""
from __future__ import annotations

import asyncio
import re
import inspect
from contextlib import AsyncExitStack
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Awaitable, Callable, Sequence, TypeAlias
from zoneinfo import ZoneInfo

from sentinel.execution.contract import (
    BrokerAccountIdentity,
    BrokerAccountSnapshot,
    BrokerAssetRules,
    BrokerAssetRulesExpired,
    BrokerCloseValuation,
    BrokerExactOrderLookup,
    BrokerFill,
    BrokerFillIntervalEvidence,
    BrokerInstrument,
    BrokerObservation,
    BrokerOrder,
    CommandOutcome,
    ExecutionBroker,
    MalformedBrokerEvidence,
    OrderTerms,
    Side,
)


class BrokerAuthorityRefused(RuntimeError):
    """A broker-facing identity, integrity, or authority check refused.

    Read transport failures deliberately do not use this type: only failures
    raised before or after transport by the execution gateway and guard are
    typed this way, so orchestration can latch integrity/revocation while
    continuing to retry an uncertain broker read. A narrower retryable subtype
    may be used for temporary readiness or settlement evidence.
    """


class BrokerAuthorityCheckFailed(BrokerAuthorityRefused):
    """The check raised unexpectedly; its cause may be temporary unavailability.

    This carries no authority. Only an outer reviewed dependency classifier may
    choose retry; explicit identity/integrity/revocation refusals keep their type.
    """


class PreTransportAuthorityRefused(BrokerAuthorityRefused):
    """Fresh authority disappeared before the broker mutation was attempted.

    This is intentionally distinguishable from a transport exception.  The
    inner broker has not been called, so translating this refusal to UNKNOWN
    would falsely claim uncertainty about a request that the guard prevented.
    The already-durable SEND_PENDING row remains recoverable after restart.
    """


class OrderFundingNotReady(RuntimeError):
    """The fixed order is currently unaffordable; no submit was attempted."""


class OrderEvidenceNotReady(PreTransportAuthorityRefused):
    """This security lacks a fresh quote/funding; its transport was prevented."""


class PurchaseRulesExpired(OrderEvidenceNotReady):
    """Only the exact unsent purchase has exhausted its instrument evidence."""


@dataclass
class _PaperSubmitWindow:
    adapter: object
    client_key: str
    side: Side
    economics: tuple
    window: tuple[datetime, datetime] | None
    task: object
    rules: BrokerAssetRules | None = None
    used: bool = False
    headers_started: bool = False
    refusal: OrderEvidenceNotReady | None = None


_PAPER_SUBMIT_WINDOW: ContextVar[_PaperSubmitWindow | None] = ContextVar(
    "_PAPER_SUBMIT_WINDOW", default=None)


def _require_committed_sale(adapter, client_key, scope):
    from sentinel.execution import submission_group
    group = submission_group.sale_group()
    if group is not None:
        sale = group.sales.get(client_key)
        if (scope is None or sale is None or not sale.committed or sale.task is not asyncio.current_task()
                or group.paper_seller._inner is not adapter):
            raise PreTransportAuthorityRefused("native sale requires its committed send checkpoint")


def require_paper_submit_window(adapter, *, client_key, side, instrument, quantity, terms, notional):
    """Consume the order's own clock check at the last boundary before POST."""
    scope = _PAPER_SUBMIT_WINDOW.get()
    _require_committed_sale(adapter, client_key, scope)
    if scope is None:
        return
    if (scope.used or scope.adapter is not adapter
            or scope.client_key != client_key or scope.side is not side
            or scope.economics != (instrument, quantity, terms, notional)
            or scope.task is not asyncio.current_task()):
        raise PreTransportAuthorityRefused("PAPER submission requires its own unused order window")
    scope.used = True
    _check_paper_scope_clock(scope)


async def admit_planned_paper_sale(adapter, *, asset_id, client_key, side, instrument, quantity, terms, notional):
    """Move the original planned sale to SEND_PENDING only at its native POST."""
    from sentinel.execution import submission_group
    group = submission_group.sale_group()
    if group is None:
        return
    scope = _PAPER_SUBMIT_WINDOW.get()
    sale = group.sales.get(client_key)
    if (sale is None or scope is None or group.paper_seller._inner is not adapter or scope.adapter is not adapter
            or sale.task is not asyncio.current_task() or scope.task is not sale.task or scope.used
            or scope.client_key != client_key or scope.side is not Side.SELL or side is not Side.SELL
            or scope.economics != (instrument, quantity, terms, notional) or sale.attempted):
        raise PreTransportAuthorityRefused("native sale lacks its original guarded writer and command")
    command = sale.command
    if (command.instrument != instrument or command.instrument.broker_id != asset_id
            or command.quantity != quantity or command.order_terms != terms
            or command.notional is not None or notional is not None):
        raise PreTransportAuthorityRefused("native sale differs from its durable planned economics")
    async with group.paper_seller.submission_lock:
        _check_paper_scope_clock(scope)
        await group.paper_seller._authorize_mutation(BrokerOperation.SUBMIT)
        _check_paper_scope_clock(scope)
        sale.attempted = True
        try:
            sale.promote()
        except Exception as exc:
            submission_group.stop(client_key)
            raise PreTransportAuthorityRefused("native sale send checkpoint could not be committed") from exc
        sale.committed = True


def recheck_paper_before_headers(adapter, *, client_key):
    scope = _PAPER_SUBMIT_WINDOW.get()
    _require_committed_sale(adapter, client_key, scope)
    if scope is None:
        return
    if (scope.headers_started or not scope.used or scope.adapter is not adapter
            or scope.client_key != client_key or scope.task is not asyncio.current_task()):
        raise PreTransportAuthorityRefused("PAPER order header write does not match its dispatch")
    scope.headers_started = True
    _check_paper_scope_clock(scope)


def _check_paper_scope_clock(scope):
    from sentinel.execution import submission_group
    if submission_group.stopped(scope.client_key):
        scope.refusal = OrderEvidenceNotReady("independent submission stopped before PAPER transport")
        raise scope.refusal
    if scope.window is None and scope.rules is None:
        return
    try:
        now = scope.adapter._now()
    except (MalformedBrokerEvidence, TypeError, ValueError):
        now = None
    if not isinstance(now, datetime) or now.utcoffset() is None or (
            scope.window is not None and not scope.window[0] <= now < scope.window[1]):
        reason = ("PAPER reduction is outside the plan's regular session" if scope.side is Side.SELL
                  else "PAPER BUY is outside the plan's opening window")
        scope.refusal = OrderEvidenceNotReady(reason)
        raise scope.refusal
    if scope.rules is not None:
        try:
            scope.rules.require_current(scope.economics[0], now)
        except BrokerAssetRulesExpired as exc:
            error = (PurchaseRulesExpired if scope.side is Side.BUY and scope.economics[3] is not None
                     and submission_group.member(scope.client_key) else OrderEvidenceNotReady)
            scope.refusal = error(str(exc))
            raise scope.refusal from exc
        except ValueError as exc:
            scope.refusal = OrderEvidenceNotReady(str(exc))
            raise scope.refusal from exc


class InsufficientPurchaseCash(OrderEvidenceNotReady):
    """A fresh native balance cannot fund this exact market purchase."""


class PurchaseInstrumentUnavailable(OrderEvidenceNotReady):
    """A fresh lookup confirms this exact purchase cannot presently trade."""


class BrokerOperation(str, Enum):
    IDENTIFY_ACCOUNT = "identify_account"
    ACCOUNT_SNAPSHOT = "account_snapshot"
    ACCOUNT_CLOSE_VALUATION = "account_close_valuation"
    ACCOUNT_FILL_INTERVAL_EVIDENCE = "account_fill_interval_evidence"
    RESOLVE_INSTRUMENT = "resolve_instrument"
    ASSET_RULES = "asset_rules"
    MARKET_CLOCK = "market_clock"
    OPENING_PRICES = "opening_prices"
    ACCOUNT_CASH_ACTIVITIES = "account_cash_activities"
    OBSERVE = "observe"
    OBSERVE_WITH_TERMINAL_RECOVERY = "observe_with_terminal_recovery"
    FIND_BY_CLIENT_KEY = "find_by_client_key"
    SUBMIT = "submit"
    CANCEL = "cancel"
    RECENT_FILLS = "recent_fills"
    OWNED_ORDER_FILLS = "owned_order_fills"


def _required_text(name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be non-empty")


def _positive(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True)
class ManualExecutionGrant:
    """The exact confirmations supplied by the existing manual paper path."""

    confirm_paper_account: str
    confirm_plan_id: str
    confirm_effective_session: date
    confirm_submit_paper_orders: bool

    def __post_init__(self) -> None:
        _required_text("confirm_paper_account", self.confirm_paper_account)
        _required_text("confirm_plan_id", self.confirm_plan_id)
        if type(self.confirm_effective_session) is not date:
            raise TypeError("confirm_effective_session must be a date")
        if self.confirm_submit_paper_orders is not True:
            raise ValueError(
                "manual execution grant requires explicit paper-submit "
                "confirmation")


@dataclass(frozen=True)
class AttendedPaperExecutionGrant:
    """Explicit, uncertifiable intraday rehearsal authority for one plan."""

    run_id: str
    paper_account_id: str
    plan_id: str
    effective_session: date
    not_before: datetime
    not_after: datetime

    def __post_init__(self) -> None:
        for name in ('run_id', 'paper_account_id', 'plan_id'):
            _required_text(name, getattr(self, name))
        if type(self.effective_session) is not date:
            raise TypeError('attended grant requires an effective session')
        from sentinel.feed import calendar
        opened, closed = calendar.session_window(self.effective_session)
        if (self.not_before.utcoffset() is None or self.not_after.utcoffset() is None
                or not opened <= self.not_before < self.not_after <= closed
                or self.not_after - self.not_before > timedelta(minutes=30)):
            raise ValueError('attended paper window must fit within 30 regular-session minutes')


@dataclass(frozen=True)
class PaperPreparationGrant:
    """Read-only identity for preparation-time paper-account observation.

    Preparation may need a freshly authorized account read, but it must not
    manufacture the explicit submission confirmation carried by a manual
    execution grant.  This grant is therefore rejected structurally by both
    mutation methods before a guard callback or broker transport can run.
    """

    expected_account: str
    decision_session: date

    def __post_init__(self) -> None:
        _required_text("expected_account", self.expected_account)
        if type(self.decision_session) is not date:
            raise TypeError("decision_session must be a date")


@dataclass(frozen=True)
class FencedPaperRecoveryGrant:
    """Exact owned-command GET authority during a killed PAPER installation."""

    expected_account: str
    deployment_id: str
    takeover_epoch: int
    certificate_sha256: str
    control_generation: int
    installation_sha256: str
    command_keys: tuple[str, ...]
    command_order_ids: tuple[tuple[str, str], ...]
    git_commit: str
    runtime_image_digest: str

    def __post_init__(self) -> None:
        for name in ("expected_account", "deployment_id"):
            _required_text(name, getattr(self, name))
        for name in ("takeover_epoch", "control_generation"):
            _positive(name, getattr(self, name))
        for name in ("certificate_sha256", "installation_sha256"):
            if re.fullmatch(r"[0-9a-f]{64}", getattr(self, name)) is None:
                raise ValueError(f"{name} must be an exact SHA256")
        if (re.fullmatch(r"[0-9a-f]{40}", self.git_commit) is None
                or re.fullmatch(r"sha256:[0-9a-f]{64}", self.runtime_image_digest) is None):
            raise ValueError("fenced recovery installed image identity is malformed")
        if (type(self.command_keys) is not tuple or not self.command_keys
                or any(type(key) is not str or not key for key in self.command_keys)
                or tuple(sorted(set(self.command_keys))) != self.command_keys):
            raise ValueError("fenced recovery requires sorted, unique owned command keys")
        if (type(self.command_order_ids) is not tuple
                or any(type(pair) is not tuple or len(pair) != 2
                       or any(type(value) is not str or not value for value in pair)
                       for pair in self.command_order_ids)
                or tuple(sorted(set(self.command_order_ids))) != self.command_order_ids
                or len({key for key, _ in self.command_order_ids}) != len(self.command_order_ids)
                or any(key not in self.command_keys for key, _ in self.command_order_ids)):
            raise ValueError("fenced recovery durable order IDs are not exact-owned")


@dataclass(frozen=True)
class AutomationExecutionGrant:
    """Standing automation identity, never a substitute for plan economics."""

    operation_scope: str
    cycle_id: str
    control_generation: int
    holder_id: str
    fence_token: int
    broker_account_id: str
    takeover_epoch: int
    rollout_mode: str
    rollout_version: int
    certificate_sha256: str
    cancellation_check: Callable[[], None] | None = None
    config_sha256: str | None = None
    reduction_only_reconciliation_id: str | None = None

    def __post_init__(self) -> None:
        if self.operation_scope not in {"PREPARE", "RECOVER", "EXECUTE"}:
            raise ValueError(
                "automation operation_scope must be PREPARE, RECOVER, or "
                "EXECUTE")
        for name in (
                "cycle_id", "holder_id", "broker_account_id",
                "rollout_mode"):
            _required_text(name, getattr(self, name))
        for name in (
                "control_generation", "fence_token", "takeover_epoch",
                "rollout_version"):
            _positive(name, getattr(self, name))
        if not isinstance(self.certificate_sha256, str) or re.fullmatch(
                r"[0-9a-f]{64}", self.certificate_sha256) is None:
            raise ValueError(
                "certificate_sha256 must be 64 lowercase hexadecimal "
                "characters")
        if self.config_sha256 is not None and re.fullmatch(r"[0-9a-f]{64}", self.config_sha256) is None:
            raise ValueError("automation configuration must be an exact SHA256")
        if (self.cancellation_check is not None
                and not callable(self.cancellation_check)):
            raise TypeError("cancellation_check must be callable")
        if self.reduction_only_reconciliation_id is not None:
            if self.operation_scope != "EXECUTE":
                raise ValueError("reductions-only scope requires an EXECUTE grant")
            _required_text("reduction_only_reconciliation_id", self.reduction_only_reconciliation_id)

    def require_active(self) -> None:
        if self.cancellation_check is not None:
            self.cancellation_check()


@dataclass(frozen=True)
class LiveExecutionGrant:
    """Explicit LIVE operation identity; signed authority remains independent."""

    subject: object
    operation_scope: str
    plan_id: str | None = None
    effective_session: date | None = None
    confirm_submit_live_orders: bool = False

    def __post_init__(self) -> None:
        from sentinel.execution.native_readonly import ExecutionSubject
        from sentinel.trading_environment import TradingEnvironment
        if (type(self.subject) is not ExecutionSubject
                or self.subject.environment is not TradingEnvironment.LIVE):
            raise TypeError("LIVE grant requires its exact LIVE execution subject")
        if self.operation_scope not in {"PREPARE", "RECOVER", "EXECUTE"}:
            raise ValueError("LIVE grant has an unknown operation scope")
        if self.operation_scope == "EXECUTE":
            if (not self.plan_id or type(self.effective_session) is not date
                    or self.confirm_submit_live_orders is not True):
                raise ValueError("LIVE execution requires exact plan/session and explicit submission confirmation")


ExecutionGrant: TypeAlias = (
    PaperPreparationGrant | FencedPaperRecoveryGrant | ManualExecutionGrant | AutomationExecutionGrant
    | AttendedPaperExecutionGrant | LiveExecutionGrant)
BeforeRead: TypeAlias = Callable[
    [ExecutionGrant, BrokerOperation], Awaitable[None]]
AfterRead: TypeAlias = Callable[
    [ExecutionGrant, BrokerOperation, object], Awaitable[None]]
BeforeMutation: TypeAlias = Callable[
    [ExecutionGrant, BrokerOperation], Awaitable[None]]


@dataclass(frozen=True)
class ExecutionBrokerGuard:
    """The three fresh checks required around the broker protocol."""

    before_read: BeforeRead
    after_read: AfterRead
    before_mutation: BeforeMutation

    def __post_init__(self) -> None:
        for name in ("before_read", "after_read", "before_mutation"):
            if not callable(getattr(self, name)):
                raise TypeError(f"{name} must be callable")


class GuardedExecutionBroker(ExecutionBroker):
    """Protocol-complete wrapper that freshly revalidates every broker call."""

    def __init__(
            self, *, inner: ExecutionBroker, grant: ExecutionGrant,
            guard: ExecutionBrokerGuard, protected_funding=None,
            issuer_admission_check=None, live_policy=None,
            market_buy_funding=None) -> None:
        if not isinstance(grant, (PaperPreparationGrant, FencedPaperRecoveryGrant, ManualExecutionGrant,
                                  AutomationExecutionGrant, AttendedPaperExecutionGrant,
                                  LiveExecutionGrant)):
            raise TypeError("grant must be a typed execution grant")
        if not isinstance(guard, ExecutionBrokerGuard):
            raise TypeError("guard must be an ExecutionBrokerGuard")
        if isinstance(inner, GuardedExecutionBroker):
            raise TypeError("an execution broker may be guarded exactly once")
        self._inner = inner
        self._grant = grant
        self._guard = guard
        from sentinel.trading_environment import TradingEndpoint, TradingEndpointRefused, TradingEnvironment
        try:
            self._live = TradingEndpoint.parse(getattr(inner, "base_url", "")).environment is TradingEnvironment.LIVE
        except TradingEndpointRefused:
            self._live = False
        if self._live:
            from sentinel.execution.live_transport import LiveExecutionPolicy
            if type(live_policy) is not LiveExecutionPolicy:
                raise TypeError("LIVE broker requires the canonical order policy")
            if not isinstance(grant, (LiveExecutionGrant, AutomationExecutionGrant)):
                raise TypeError("PAPER grants cannot authorize LIVE execution")
        elif live_policy is not None or isinstance(grant, LiveExecutionGrant):
            raise TypeError("LIVE policy or grant cannot authorize PAPER execution")
        self._live_policy = live_policy
        self._unsent_proofs = {}
        self._active_submit_keys = set()
        self._sizing_rules = {}
        self._reserved_market_inputs = {}
        self._reserved_account_book = None
        # Funding and the journal share the writer's database connection. Serialize
        # their use while allowing independently authorized HTTP requests to overlap.
        self.submission_lock = asyncio.Lock()
        if protected_funding is not None and not callable(protected_funding):
            raise TypeError("protected_funding must be a canonical funding callback")
        self._protected_funding = protected_funding
        if market_buy_funding is not None and not callable(market_buy_funding):
            raise TypeError("market_buy_funding must be a canonical funding callback")
        self._market_buy_funding = market_buy_funding
        if issuer_admission_check is not None and not callable(issuer_admission_check):
            raise TypeError('issuer_admission_check must be a synchronous canonical callback')
        self._issuer_admission_check = issuer_admission_check
        self.capabilities = inner.capabilities
        self.certification_name = getattr(inner, "certification_name", None)
        if isinstance(grant, AttendedPaperExecutionGrant):
            # An attended test window must never become signed production
            # authority even when its inner adapter is itself certified.
            self.certification_name = 'attended-paper-test-only'
            self.certified_adapter_identity = None
            return
        from sentinel.execution.certification import (
            AdapterNotCertified, certify_wrapper)

        try:
            self.certified_adapter_identity = certify_wrapper(
                self, inner, wrapper_kind="generation-fenced-execution")
        except AdapterNotCertified:
            # Canonical wrappers remain useful as fail-closed capability
            # membranes in conformance tests. Paper activation still requires
            # a composition-issued identity. A wrapper subclass is rejected by
            # certify_wrapper before this compatibility seam and is never
            # canonical production composition.
            if type(self) is not GuardedExecutionBroker:
                raise
            self.certified_adapter_identity = None

    @property
    def grant(self) -> ExecutionGrant:
        return self._grant

    @property
    def guard(self) -> ExecutionBrokerGuard:
        return self._guard

    @staticmethod
    def _has_optional_override(inner: ExecutionBroker, name: str) -> bool:
        implementation = getattr(type(inner), name, None)
        base = getattr(ExecutionBroker, name, None)
        return callable(implementation) and implementation is not base

    @property
    def supports_market_clock(self) -> bool:
        return self._has_optional_override(self._inner, "market_clock")

    @property
    def supports_account_cash_activities(self) -> bool:
        return (self.capabilities.account_cash_activity_evidence is True
                and self._has_optional_override(
                    self._inner, "account_cash_activities"))

    @property
    def supports_account_close_valuation(self) -> bool:
        # Method presence alone is explicitly not certification.  Alpaca's
        # quarantined Portfolio History reader is callable by its acceptance
        # harness but remains unreachable through the production guard until a
        # reviewed capability promotion says otherwise.
        return (self.capabilities.account_close_valuation is True
                and self._has_optional_override(
                    self._inner, "account_close_valuation"))

    @property
    def supports_account_fill_interval_evidence(self) -> bool:
        return (self.capabilities.account_fill_interval_evidence is True
                and self._has_optional_override(
                    self._inner, "account_fill_interval_evidence"))

    @property
    def financial_activity_sse(self) -> bool:
        return getattr(self._inner, "financial_activity_sse", False) is True

    @property
    def supports_owned_order_fills(self) -> bool:
        return (not self._live and getattr(self._inner, "supports_owned_order_fills", False) is True
                and self._has_optional_override(self._inner, "owned_order_fills"))

    async def _read(self, operation: BrokerOperation, call):
        from sentinel.opening_stage_log import broker_read

        if (isinstance(self._grant, FencedPaperRecoveryGrant)
                and operation not in {BrokerOperation.IDENTIFY_ACCOUNT,
                                      BrokerOperation.OBSERVE,
                                      BrokerOperation.FIND_BY_CLIENT_KEY,
                                      BrokerOperation.OWNED_ORDER_FILLS}):
            raise BrokerAuthorityRefused("fenced PAPER recovery permits only owned-command GETs")
        try:
            if isinstance(self._grant, AutomationExecutionGrant):
                self._grant.require_active()
            with broker_read(operation.value, "before_read"):
                await self._guard.before_read(self._grant, operation)
        except BrokerAuthorityRefused:
            raise
        except Exception as exc:                              # noqa: BLE001
            raise BrokerAuthorityCheckFailed(
                f"{operation.value} before-read authority check failed: "
                f"{type(exc).__name__}: {exc}") from exc
        with broker_read(operation.value, "adapter"):
            result = await call()
        try:
            if isinstance(self._grant, AutomationExecutionGrant):
                self._grant.require_active()
            with broker_read(operation.value, "after_read"):
                await self._guard.after_read(self._grant, operation, result)
        except BrokerAuthorityRefused:
            raise
        except Exception as exc:                              # noqa: BLE001
            raise BrokerAuthorityCheckFailed(
                f"{operation.value} after-read authority check failed: "
                f"{type(exc).__name__}: {exc}") from exc
        return result

    async def _authorize_mutation(self, operation: BrokerOperation) -> None:
        """Normalize every guard failure as known-before-transport refusal."""
        try:
            await self._guard.before_mutation(self._grant, operation)
            if isinstance(self._grant, AutomationExecutionGrant):
                # This is deliberately after the awaited fresh database check
                # and immediately before the non-awaited transport handoff.
                self._grant.require_active()
            if isinstance(self._grant, AttendedPaperExecutionGrant):
                now_reader = getattr(self._inner, '_now', None)
                now = now_reader() if callable(now_reader) else None
                if (not isinstance(now, datetime) or now.utcoffset() is None
                        or not self._grant.not_before <= now < self._grant.not_after):
                    raise ValueError('attended paper mutation is outside its explicit window')
        except PreTransportAuthorityRefused:
            raise
        except Exception as exc:                              # noqa: BLE001
            raise PreTransportAuthorityRefused(
                f"{operation.value} authority check failed before transport: "
                f"{type(exc).__name__}: {exc}") from exc

    async def identify_account(self) -> BrokerAccountIdentity:
        return await self._read(
            BrokerOperation.IDENTIFY_ACCOUNT,
            self._inner.identify_account)

    async def account_snapshot(self) -> BrokerAccountSnapshot:
        return await self._read(
            BrokerOperation.ACCOUNT_SNAPSHOT,
            self._inner.account_snapshot)

    async def account_close_valuation(
            self, *, session: date) -> BrokerCloseValuation:
        if not self.supports_account_close_valuation:
            raise AttributeError(
                "execution broker has no certified close valuation")

        async def read():
            return await self._inner.account_close_valuation(session=session)

        return await self._read(BrokerOperation.ACCOUNT_CLOSE_VALUATION, read)

    async def account_fill_interval_evidence(
            self, *, session: date,
            interval_start: datetime) -> BrokerFillIntervalEvidence:
        if not self.supports_account_fill_interval_evidence:
            raise AttributeError(
                "execution broker has no certified account fill interval")

        async def read():
            return await self._inner.account_fill_interval_evidence(
                session=session, interval_start=interval_start)

        return await self._read(
            BrokerOperation.ACCOUNT_FILL_INTERVAL_EVIDENCE, read)

    async def resolve_instrument(
            self, *, security_id: str, symbol: str) -> BrokerInstrument:
        from sentinel.execution.contract import BrokerInstrumentUnavailable

        async def read():
            try:
                return await self._inner.resolve_instrument(
                    security_id=security_id, symbol=symbol)
            except BrokerInstrumentUnavailable as exc:
                return exc

        result = await self._read(BrokerOperation.RESOLVE_INSTRUMENT, read)
        if isinstance(result, BrokerInstrumentUnavailable):
            raise result
        return result

    async def _read_groups(self, operation, items, read_one):
        """Limit simultaneous native GETs and bracket each chunk with the grant."""
        items = tuple(items)
        results = []
        for start in range(0, len(items), 4):
            chunk = items[start:start + 4]
            async def read():
                return tuple(await asyncio.gather(*(read_one(item) for item in chunk), return_exceptions=True))
            results.extend(await self._read(operation, read))
        return results

    @property
    def uses_native_paper_asset_ids(self):
        from sentinel.execution.alpaca_asset_id import AssetIdAlpacaExecutionBroker
        from sentinel.trading_environment import TradingEnvironment
        return (not self._live and type(self._inner) is AssetIdAlpacaExecutionBroker
                and self._inner.environment is TradingEnvironment.PAPER)

    @property
    def supports_sizing_asset_batch(self):
        return self.uses_native_paper_asset_ids

    async def resolve_sizing_instruments(self, symbols):
        """One current asset response supplies both mapping and sizing eligibility."""
        if not self.supports_sizing_asset_batch:
            raise BrokerAuthorityRefused("grouped sizing requires the asset-ID PAPER adapter")
        async def resolve(item):
            security_id, symbol = item
            return await self._inner.resolve_instrument_and_rules(security_id=security_id, symbol=symbol)
        values = await self._read_groups(BrokerOperation.RESOLVE_INSTRUMENT, symbols.items(), resolve)
        results = {}
        for security_id, value in zip(symbols, values, strict=True):
            if isinstance(value, BaseException):
                results[security_id] = value
            else:
                instrument, rules = value
                results[security_id] = instrument
                if rules is not None:
                    self._sizing_rules[instrument] = rules
        return results

    async def sizing_asset_rules(self, instrument):
        rules = self._sizing_rules.pop(instrument, None)
        if rules is not None:
            try:
                rules.require_current(instrument, self._inner._now())
            except ValueError:
                pass
            else:
                return rules
        return await self.asset_rules(instrument=instrument)

    async def find_reserved_orders(self, keys):
        if self._live or not isinstance(self._grant, (ManualExecutionGrant, AutomationExecutionGrant)):
            raise BrokerAuthorityRefused("reserved order lookup requires a PAPER execution grant")
        values = await self._read_groups(BrokerOperation.FIND_BY_CLIENT_KEY, keys, self._inner.find_by_client_key)
        for value in values:
            if isinstance(value, BaseException):
                raise value
        return dict(zip(keys, values, strict=True))

    async def _prefetch_reserved_market_inputs(self, commands):
        """Group GETs only. Each member still needs its own current financial proof."""
        from sentinel.execution import submission_group
        if not (self.supports_sizing_asset_batch and 2 <= len(commands) <= 4
                and isinstance(self._grant, (AutomationExecutionGrant, ManualExecutionGrant))
                and getattr(self._grant, "operation_scope", "EXECUTE") == "EXECUTE"):
            return
        owned = submission_group.owner(commands[0].client_key)
        if owned is None or any(submission_group.owner(c.client_key) is not owned
                or c.side is not Side.BUY for c in commands):
            return
        async def rules_for(command):
            return await self._inner.asset_rules(instrument=command.instrument)

        try:
            clock = await self.market_clock()
            if not clock.is_open:
                return
            rules = await self._read_groups(BrokerOperation.ASSET_RULES, commands, rules_for)
        except Exception:
            # No SEND_PENDING or POST is authorized by this optional prefetch.
            # Each member still enters its usual guarded read and refusal path.
            return
        self._reserved_market_inputs = {
            command.client_key: (owned, command.instrument, clock, rule)
            for command, rule in zip(commands, rules, strict=True)
            if type(rule) is BrokerAssetRules and rule.instrument == command.instrument}

    def _take_market_inputs(self, key, instrument):
        from sentinel.execution import submission_group
        entry = self._reserved_market_inputs.pop(key, None)
        if entry is None:
            return None
        owner, expected, clock, rules = entry
        if owner is not submission_group.owner(key) or expected != instrument:
            return None
        now = self._inner._now()
        if not (timedelta(0) <= now - clock.timestamp <= timedelta(seconds=30)
                and now.date() == clock.timestamp.date() and now < clock.next_close):
            return None
        try:
            rules.require_current(instrument, now)
        except ValueError:
            return None
        return clock, rules

    async def _current_reserved_account(self, key):
        """Read both native endpoints in order and bind their results to this funding call."""
        from sentinel.execution import submission_group
        if not (self.supports_sizing_asset_batch and self.submission_lock.locked()
                and key in self._active_submit_keys and submission_group.owner(key) is not None
                and submission_group.known_unsent(key)):
            raise OrderEvidenceNotReady("reserved funding requires the active unsent submission")
        if isinstance(self._grant, ManualExecutionGrant):
            expected_account = self._grant.confirm_paper_account
        elif isinstance(self._grant, AutomationExecutionGrant) and self._grant.operation_scope == "EXECUTE":
            expected_account = self._grant.broker_account_id
        else:
            raise BrokerAuthorityRefused("reserved funding requires PAPER execution authority")

        async def read():
            account = await self._inner.account_snapshot()
            if not (isinstance(account, BrokerAccountSnapshot) and account.identity.broker == "alpaca"
                    and account.identity.account_id == expected_account):
                raise OrderEvidenceNotReady("reserved funding account differs from the authorized account")
            return account, await self._inner.observe()

        account, observation = await self._read(BrokerOperation.OBSERVE, read)
        if (not isinstance(observation, BrokerObservation)
                or observation.account_identity is None
                or observation.account_identity.broker != account.identity.broker
                or observation.account_identity.account_id != account.identity.account_id
                or observation.account_identity.raw.get("id") != account.identity.raw.get("id")):
            raise OrderEvidenceNotReady("reserved account and observation identify different accounts")
        self._reserved_account_book = key, asyncio.current_task(), account, observation
        return account

    def _take_reserved_observation(self, key, account):
        receipt = self._reserved_account_book
        if receipt is None or receipt[0] != key or receipt[1] is not asyncio.current_task() or receipt[2] is not account:
            return None
        self._reserved_account_book = None
        return receipt[3]

    async def market_clock(self):
        if not self.supports_market_clock:
            raise AttributeError("execution broker does not expose a broker market clock")

        async def read():
            return await self._inner.market_clock()

        return await self._read(BrokerOperation.MARKET_CLOCK, read)

    async def opening_prices(self, *, session: date, instruments):
        self.capabilities.require("regular_session_open_prices")
        async def read():
            return await self._inner.opening_prices(session=session, instruments=instruments)
        return await self._read(BrokerOperation.OPENING_PRICES, read)

    async def account_cash_activities(self, *, after: datetime,
                                      through: datetime,
                                      since_event_id: str | None = None):
        if not self.supports_account_cash_activities:
            raise AttributeError(
                "execution broker does not expose account cash activities")

        async def read():
            kwargs = {"after": after, "through": through}
            if since_event_id is not None:
                kwargs["since_event_id"] = since_event_id
            return await self._inner.account_cash_activities(**kwargs)

        return await self._read(BrokerOperation.ACCOUNT_CASH_ACTIVITIES, read)

    async def observe(self) -> BrokerObservation:
        return await self._read(BrokerOperation.OBSERVE, self._inner.observe)

    async def observe_with_terminal_recovery(
            self, *, submitted_after: datetime,
            processed_through: datetime) -> BrokerObservation:
        if isinstance(self._grant, FencedPaperRecoveryGrant):
            raise BrokerAuthorityRefused(
                "fenced PAPER recovery has no certified terminal scan")
        async def read():
            return await self._inner.observe_with_terminal_recovery(
                submitted_after=submitted_after,
                processed_through=processed_through)

        return await self._read(
            BrokerOperation.OBSERVE_WITH_TERMINAL_RECOVERY, read)

    async def find_by_client_key(
            self, client_key: str) -> BrokerExactOrderLookup:
        if (isinstance(self._grant, FencedPaperRecoveryGrant)
                and client_key not in self._grant.command_keys):
            raise BrokerAuthorityRefused("fenced PAPER recovery exact key is not retained")
        async def read():
            return await self._inner.find_by_client_key(client_key)

        result = await self._read(BrokerOperation.FIND_BY_CLIENT_KEY, read)
        if isinstance(self._grant, FencedPaperRecoveryGrant):
            if result.client_key != client_key:
                raise BrokerAuthorityRefused("fenced PAPER recovery exact response changed its requested key")
            expected_id = dict(self._grant.command_order_ids).get(client_key)
            if (expected_id is not None and result.order is not None
                    and result.order.broker_order_id != expected_id):
                raise BrokerAuthorityRefused(
                    "fenced PAPER recovery exact response changed its durable order ID")
        return result

    async def submit(
            self, *, client_key: str, instrument: BrokerInstrument,
            side: Side, quantity: Decimal | None,
            order_terms: OrderTerms = OrderTerms(),
            notional: Decimal | None = None) -> CommandOutcome:
        if client_key in self._active_submit_keys:
            raise PreTransportAuthorityRefused("the same order already has a submission in progress")
        self._active_submit_keys.add(client_key)
        self._unsent_proofs.pop(client_key, None)
        try:
            return await self._submit_attempt(client_key=client_key, instrument=instrument, side=side,
                                              quantity=quantity, order_terms=order_terms, notional=notional)
        finally:
            self._active_submit_keys.discard(client_key)

    async def _submit_attempt(self, *, client_key, instrument, side, quantity, order_terms, notional):
        from sentinel.execution import submission_group
        economics = (client_key, instrument, side, quantity, order_terms, notional)

        def prove_unsent(exc):
            nonce = object()
            self._unsent_proofs[client_key] = (nonce, economics)
            exc._not_transported = nonce

        try:
            async with AsyncExitStack() as scope:
                parallel_inputs = not self._live and side is Side.BUY and submission_group.member(client_key)
                if not parallel_inputs:
                    await scope.enter_async_context(self.submission_lock)
                if submission_group.stopped(client_key):
                    raise OrderEvidenceNotReady("independent submission stopped before broker checks")
                live_permit, paper_window, rules = await self._prepare_submit(
                    client_key=client_key, instrument=instrument, side=side,
                    quantity=quantity, order_terms=order_terms, notional=notional,
                    funding_lock=scope if parallel_inputs else None)
                if submission_group.stopped(client_key):
                    raise OrderEvidenceNotReady("independent submission stopped during broker checks")
        except PreTransportAuthorityRefused as exc:
            # Issued only before the inner submit call. An inner transport
            # exception, even one with the same class, cannot acquire a proof.
            prove_unsent(exc)
            raise
        kwargs = dict(client_key=client_key, instrument=instrument,
                      side=side, quantity=quantity)
        if order_terms != OrderTerms():
            kwargs["order_terms"] = order_terms
        if notional is not None:
            kwargs["notional"] = notional
        submission_group.entering_transport(client_key)
        if self._live:
            from sentinel.execution.live_transport import _mutation_scope, _transport_prevented
            try:
                with _mutation_scope(live_permit):
                    return await self._inner.submit(**kwargs)
            except PreTransportAuthorityRefused as exc:
                if _transport_prevented(live_permit, exc):
                    prove_unsent(exc)
                raise
        if paper_window is not None or submission_group.member(client_key):
            scope = _PaperSubmitWindow(
                self._inner, client_key, side, (instrument, quantity, order_terms, notional),
                paper_window, asyncio.current_task(), rules)
            token = _PAPER_SUBMIT_WINDOW.set(scope)
            try:
                return await self._inner.submit(**kwargs)
            except OrderEvidenceNotReady as exc:
                if scope.refusal is exc:
                    prove_unsent(exc)
                raise
            finally:
                _PAPER_SUBMIT_WINDOW.reset(token)
        return await self._inner.submit(**kwargs)

    def consume_not_transported(self, exc, command) -> None:
        """Validate a single-use, exact-command proof before journal restoration."""
        nonce = getattr(exc, '_not_transported', None)
        actual = self._unsent_proofs.get(command.client_key)
        expected = (command.client_key, command.instrument, command.side,
                    command.quantity, command.order_terms, command.notional)
        if (not isinstance(exc, PreTransportAuthorityRefused)
                or nonce is None or actual != (nonce, expected)):
            raise ValueError('no matching unused pre-transport submission proof')
        del self._unsent_proofs[command.client_key]

    @staticmethod
    def _require_selected_buy_terms(*, side: Side, order_terms: OrderTerms):
        if side is not Side.BUY:
            return None
        from sentinel.execution.market_buy_policy import MarketBuyPolicy
        from sentinel.execution.protected_limits import ProtectedLimitPolicy
        from sentinel.execution.target_reprojection import TargetProjectionRefused
        try:
            market = MarketBuyPolicy.from_env()
            selected = ProtectedLimitPolicy.from_env()
        except TargetProjectionRefused as exc:
            raise PreTransportAuthorityRefused(f"BUY policy configuration refused: {exc}") from exc
        if selected is not None and order_terms.order_type != "limit":
            raise PreTransportAuthorityRefused(
                "selected protected BUY policy requires immutable LIMIT/DAY terms")
        if market is not None and order_terms != OrderTerms():
            raise PreTransportAuthorityRefused(
                "selected market BUY policy requires immutable MARKET/DAY terms")
        return market

    def _require_issuer_admission(self, *, client_key, instrument, side,
                                  quantity, order_terms, notional=None) -> None:
        if side is not Side.BUY or instrument.security_id == 'SENTINEL:BIL':
            return
        try:
            if self._issuer_admission_check is None:
                if self._live:
                    raise OrderEvidenceNotReady('separate LIVE issuer admission authority is absent')
                from sentinel import local_paper
                if not local_paper.enabled():
                    return
                raise OrderEvidenceNotReady('issuer admission authority is absent')
            result = self._issuer_admission_check(client_key=client_key,
                instrument=instrument, side=side, quantity=quantity,
                order_terms=order_terms, **({"notional": notional} if notional is not None else {}))
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                raise TypeError('issuer admission callback must be synchronous')
            if getattr(result, 'allowed', None) is not True:
                raise OrderEvidenceNotReady(str(getattr(result, 'reason', '') or
                    'issuer admission callback returned no affirmative decision'))
        except OrderEvidenceNotReady:
            raise
        except Exception as exc:
            raise OrderEvidenceNotReady(
                f'issuer admission unavailable: {type(exc).__name__}: {exc}') from exc

    async def _prepare_submit(self, *, client_key: str,
                              instrument: BrokerInstrument, side: Side,
                              quantity: Decimal | None, order_terms: OrderTerms,
                              notional: Decimal | None = None, funding_lock=None):
        from sentinel.execution.contract import BrokerInstrumentUnavailable
        from sentinel.execution.alpaca import AlpacaExecutionBroker, require_order_transport_versions
        if isinstance(self._inner, AlpacaExecutionBroker):
            require_order_transport_versions()

        if (isinstance(self._grant, AutomationExecutionGrant)
                and self._grant.reduction_only_reconciliation_id is not None
                and side is not Side.SELL):
            raise PreTransportAuthorityRefused("reductions-only execution requires a SELL")
        live_permit = None
        paper_reduction_window = None
        if (not self._live and isinstance(self._grant, AutomationExecutionGrant)
                and self._grant.reduction_only_reconciliation_id is not None):
            from sentinel.feed import calendar
            now_reader = getattr(self._inner, "_now", None)
            if not callable(now_reader):
                raise PreTransportAuthorityRefused("PAPER sale-only recovery requires a fresh broker clock")
            now = now_reader()
            if not isinstance(now, datetime) or now.utcoffset() is None:
                raise PreTransportAuthorityRefused("PAPER sale-only recovery requires a fresh aware broker clock")
            now = now.astimezone(ZoneInfo(calendar.EXCHANGE_TZ))
            paper_reduction_window = calendar.session_window(now.date())
        try:
            if not isinstance(order_terms, OrderTerms):
                raise TypeError("submission requires typed immutable order terms")
            order_terms.require_owned_submission(side)
            from sentinel.execution.order_amount import OrderAmount
            amount = OrderAmount(quantity=quantity, notional=notional)
            amount.require_notional_buy(side, order_terms)
            amount.require_wire_precision()
        except (TypeError, ValueError) as exc:
            raise PreTransportAuthorityRefused(str(exc)) from exc
        market = self._require_selected_buy_terms(side=side, order_terms=order_terms)
        from sentinel.execution.market_buy_policy import MarketBuyPolicy
        selected_policy = MarketBuyPolicy.from_env()
        fractional = selected_policy is not None and selected_policy.fractional
        if notional is not None and (not fractional or self._live):
            raise PreTransportAuthorityRefused("notional BUY requires the selected PAPER fractional policy")
        if notional is not None and (not self.capabilities.notional_market_buys or notional < Decimal(1)):
            raise PreTransportAuthorityRefused("notional BUY requires certified support and the one-dollar minimum")
        protected = order_terms.order_type == "limit"
        if side is Side.BUY and (market is not None) != (self._market_buy_funding is not None):
            raise PreTransportAuthorityRefused("market BUY policy differs from its funding authority")
        if market is not None:
            if (self._live or not isinstance(
                    self._grant, (ManualExecutionGrant, AutomationExecutionGrant))
                    or not self.supports_market_clock
                    or not callable(getattr(self._inner, "_now", None))
                    or not self.capabilities.regular_session_quote_prices
                    or not self.capabilities.pre_submit_instrument_revalidation):
                raise PreTransportAuthorityRefused(
                    "market BUY requires the PAPER execution grant, clock, quote, "
                    "instrument and funding authority")
            if notional is None and (not isinstance(quantity, Decimal) or not quantity.is_finite()
                    or quantity <= 0 or quantity != quantity.to_integral_value()):
                raise OrderEvidenceNotReady("market BUY requires a positive whole-share quantity")
        if self._live and side is Side.BUY and not protected:
            raise PreTransportAuthorityRefused("LIVE BUY requires protected LIMIT/DAY terms")
        if protected:
            if (self.capabilities.protected_limit_day is not True
                    or not self.supports_market_clock
                    or (self._protected_funding is None and not self._live)):
                raise PreTransportAuthorityRefused(
                    "protected LIMIT/DAY capability, clock or funding authority is absent")
        if (isinstance(self._grant, (PaperPreparationGrant, FencedPaperRecoveryGrant))
                or (isinstance(self._grant, LiveExecutionGrant)
                    and self._grant.operation_scope != "EXECUTE")
                or (isinstance(self._grant, AutomationExecutionGrant)
                    and self._grant.operation_scope != "EXECUTE")):
            raise PreTransportAuthorityRefused(
                "preparation grant is read-only; submit refused before "
                "transport")

        # XNYS remains the outer execution authority. For increases, require a
        # fresh broker clock before any mutation and a second non-awaiting clock
        # read after the signed mutation authority returns. The latter closes the
        # race where account/instrument/authority I/O begins inside the opening
        # window but reaches POST after the certified next-open deadline.
        clock = None
        prefetched = self._take_market_inputs(client_key, instrument) if funding_lock is not None else None
        if (side is Side.BUY or fractional) and self.supports_market_clock:
            try:
                clock = prefetched[0] if prefetched else await self.market_clock()
            except BrokerAuthorityRefused as exc:
                raise PreTransportAuthorityRefused(
                    f"broker clock authority unavailable before increase: {exc}") from exc
            except Exception as exc:                          # noqa: BLE001
                raise PreTransportAuthorityRefused(
                    "broker clock unavailable before increase: "
                    f"{type(exc).__name__}: {exc}") from exc
            if getattr(clock, "is_open", None) is not True:
                raise PreTransportAuthorityRefused(
                    "broker clock reports market closed; increase refused "
                    "before transport")

        from sentinel.execution.alpaca_asset_id import AssetIdAlpacaExecutionBroker
        # The exact PAPER adapter both validates native rules and places the
        # order by asset ID. Its fresh rules read below also verifies the
        # complete instrument and active/tradable status.
        revalidate_by_asset_rules = (
            fractional and not self._live
            and type(self._inner) is AssetIdAlpacaExecutionBroker)
        if self.capabilities.pre_submit_instrument_revalidation and not revalidate_by_asset_rules:
            if not instrument.broker_id:
                raise PreTransportAuthorityRefused(
                    "durable command has no broker-native instrument identity")
            try:
                current = await self.resolve_instrument(
                    security_id=instrument.security_id,
                    symbol=instrument.symbol)
            except BrokerInstrumentUnavailable as exc:
                if fractional and side is Side.BUY and exc.instrument == instrument:
                    raise PurchaseInstrumentUnavailable(
                        f"BUY_INSTRUMENT_UNAVAILABLE: {exc}") from exc
                raise PreTransportAuthorityRefused(
                    f"instrument availability/identity refused before submit: {exc}") from exc
            except BrokerAuthorityRefused as exc:
                raise PreTransportAuthorityRefused(
                    f"instrument identity unavailable before submit: {exc}") from exc
            except Exception as exc:                          # noqa: BLE001
                raise PreTransportAuthorityRefused(
                    "instrument identity unavailable before submit: "
                    f"{type(exc).__name__}: {exc}") from exc
            if (current.security_id != instrument.security_id
                    or current.symbol != instrument.symbol
                    or current.broker_id != instrument.broker_id):
                raise PreTransportAuthorityRefused(
                    "broker-native instrument identity changed before submit; "
                    f"durable={instrument}, current={current}")

        async def current_rules():
            nonlocal prefetched
            try:
                rules = prefetched[1] if prefetched else await self.asset_rules(instrument=instrument)
                prefetched = None
                now = self._inner._now()
            except BrokerInstrumentUnavailable as exc:
                if side is Side.BUY and exc.instrument == instrument:
                    raise PurchaseInstrumentUnavailable(f"BUY_INSTRUMENT_UNAVAILABLE: {exc}") from exc
                raise OrderEvidenceNotReady(f"fractional eligibility unavailable: {exc}") from exc
            except Exception as exc:
                raise OrderEvidenceNotReady(f"fractional eligibility unavailable: {exc}") from exc
            try:
                if type(rules) is not BrokerAssetRules:
                    raise ValueError("native asset eligibility requires typed rules")
                rules.require_current(instrument, now)
                if (notional is not None or (quantity is not None and quantity != quantity.to_integral_value())) and not rules.fractionable:
                    raise ValueError("asset is not currently fractionable; unresolved fractional amount retained")
                return rules
            except BrokerAssetRulesExpired as exc:
                if funding_lock is not None:
                    raise PurchaseRulesExpired(str(exc)) from exc
                raise OrderEvidenceNotReady(str(exc)) from exc
            except Exception as exc:
                raise OrderEvidenceNotReady(f"fractional eligibility unavailable: {exc}") from exc

        rules = await current_rules() if fractional else None

        from sentinel.execution.opening_prices import OpeningPriceNotReady, QUOTE_SOURCE, RegularQuotes
        quote = None
        if funding_lock is not None:
            await funding_lock.enter_async_context(self.submission_lock)
            from sentinel.execution import submission_group
            if submission_group.stopped(client_key):
                raise OrderEvidenceNotReady("independent submission stopped before funding")
        async def current_purchase_account():
            if (funding_lock is not None and self.supports_sizing_asset_batch
                    and submission_group.known_unsent(client_key)):
                return await self._current_reserved_account(client_key)
            return await self.account_snapshot()

        if notional is not None:
            from sentinel.execution.contract import available_purchase_cash
            from sentinel.execution.market_buy_policy import MARKET_BUY_HEADROOM
            from sentinel.execution.numeric import exact_decimal
            from fractions import Fraction
            try:
                account = await current_purchase_account()
                estimate = exact_decimal(Fraction(notional) + Fraction(MARKET_BUY_HEADROOM))
                spendable = available_purchase_cash(account)
                if (account.status.upper() != "ACTIVE" or account.trading_blocked
                        or account.account_blocked or account.trade_suspended_by_user):
                    raise PreTransportAuthorityRefused("account does not admit purchases")
                if estimate > spendable:
                    raise InsufficientPurchaseCash("notional plus fee headroom exceeds available cash")
                await self._market_buy_funding(client_key=client_key, instrument=instrument,
                    quantity=None, notional=notional, order_terms=order_terms, account=account,
                    estimate=estimate, session=clock.timestamp.date())
            except PreTransportAuthorityRefused:
                raise
            except Exception as exc:
                raise PreTransportAuthorityRefused(
                    f"notional funding unavailable before transport: {type(exc).__name__}: {exc}") from exc
            finally:
                self._reserved_account_book = None
        elif protected and not self._live:
            try:
                account = await self.account_snapshot()
                await self._protected_funding(
                    client_key=client_key, instrument=instrument,
                    quantity=quantity, order_terms=order_terms, account=account)
            except BrokerAuthorityRefused as exc:
                raise PreTransportAuthorityRefused(str(exc)) from exc
            except Exception as exc:
                from sentinel.execution.protected_funding import ProtectedFundingNotReady
                if isinstance(exc, ProtectedFundingNotReady):
                    raise OrderEvidenceNotReady(str(exc)) from exc
                raise PreTransportAuthorityRefused(
                    "protected maximum-cost proof unavailable: "
                    f"{type(exc).__name__}: {exc}") from exc
        elif side is Side.BUY and not self._live and self.capabilities.regular_session_quote_prices:
            try:
                quote = await self.opening_prices(session=clock.timestamp.date(),
                    instruments={instrument.security_id:instrument})
                if (not isinstance(quote, RegularQuotes)
                        or quote.broker_ids.get(instrument.security_id) != instrument.broker_id):
                    raise ValueError('executable quote names another instrument or evidence type')
                if instrument.security_id not in quote.prices:
                    raise OpeningPriceNotReady('fresh executable quote is not available')
                account = await current_purchase_account()
                # Funding does not assume a favourable fill or unsettled proceeds.
                from sentinel.execution.contract import available_purchase_cash
                from sentinel.execution.market_buy_policy import estimated_market_buy_cost
                available = available_purchase_cash(account)
                ask = quote.prices[instrument.security_id]
                if market is not None:
                    if quote.source != QUOTE_SOURCE:
                        raise PreTransportAuthorityRefused("market BUY quote requires the reviewed IEX source")
                    if (quote.session != clock.timestamp.date()
                            or quote.symbols.get(instrument.security_id) != instrument.symbol):
                        raise PreTransportAuthorityRefused("market BUY quote names another session or symbol")
                    if (account.status.upper() != "ACTIVE" or account.trading_blocked
                            or account.account_blocked or account.trade_suspended_by_user):
                        raise PreTransportAuthorityRefused("account does not admit purchases")
                    estimate = estimated_market_buy_cost(quantity, ask)
                    if estimate > available:
                        raise InsufficientPurchaseCash(
                            f"{instrument.symbol}: estimated market BUY cost exceeds native cash or buying power")
                    await self._market_buy_funding(client_key=client_key, instrument=instrument,
                        quantity=quantity, order_terms=order_terms, account=account,
                        estimate=estimate, session=quote.session)
                elif quantity * ask > available:
                    raise OrderFundingNotReady('fresh ask exceeds available cash for the fixed quantity')
            except (OpeningPriceNotReady, OrderFundingNotReady) as exc:
                raise OrderEvidenceNotReady(
                    f'{instrument.symbol}: {type(exc).__name__}: {exc}') from exc
            except PreTransportAuthorityRefused:
                raise
            except Exception as exc:
                raise PreTransportAuthorityRefused(
                    'increase quote or affordability unavailable before transport: ' + type(exc).__name__) from exc
            finally:
                self._reserved_account_book = None
        self._require_issuer_admission(client_key=client_key,
            instrument=instrument, side=side, quantity=quantity, order_terms=order_terms, notional=notional)
        if self._live:
            try:
                live_permit = await self._live_policy.authorize_submit(self._inner,
                    client_key=client_key, instrument=instrument, side=side,
                    quantity=quantity, order_terms=order_terms)
                original_recheck = live_permit.recheck
                def recheck():
                    self._require_issuer_admission(client_key=client_key,
                        instrument=instrument, side=side, quantity=quantity, order_terms=order_terms)
                    original_recheck()
                live_permit.recheck = recheck
            except PreTransportAuthorityRefused:
                raise
            except Exception as exc:
                from sentinel.execution.live_order_policy import LiveOrderDeferred
                if isinstance(exc, LiveOrderDeferred):
                    raise OrderEvidenceNotReady(str(exc)) from exc
                raise PreTransportAuthorityRefused(
                    "LIVE original order authority refused: " + type(exc).__name__) from exc
        def rules_current():
            if rules is None:
                return True
            now = self._inner._now()
            try:
                rules.require_current(instrument, now)
            except BrokerAssetRulesExpired:
                return False
            except ValueError as exc:
                raise OrderEvidenceNotReady(str(exc)) from exc
            return True

        # Only an exact, already-funded group purchase can renew an expired
        # instrument observation. Every renewal precedes a fresh mutation check.
        from sentinel.execution import submission_group
        native_sales = submission_group.sale_group()
        for attempt in range(2):
            if funding_lock is None or rules_current():
                if native_sales is None or native_sales.paper_seller is not self:
                    await self._authorize_mutation(BrokerOperation.SUBMIT)
                if rules_current():
                    break
            if funding_lock is None:
                raise OrderEvidenceNotReady("asset trading rules are stale")
            if attempt:
                raise PurchaseRulesExpired("asset trading rules are stale after renewal")
            rules = await current_rules()
        if fractional and side is Side.SELL:
            from sentinel.feed import calendar
            now = self._inner._now()
            opened, closed = calendar.session_window(now.date())
            if not opened <= now < closed:
                raise OrderEvidenceNotReady("fractional market reductions require the regular session")
            if not self._live:
                paper_reduction_window = opened, closed
        if paper_reduction_window is not None:
            opened, closed = paper_reduction_window
            now = self._inner._now()
            if not isinstance(now, datetime) or now.utcoffset() is None or not opened <= now < closed:
                raise OrderEvidenceNotReady("PAPER reduction is outside the plan's regular session")
        if side is Side.BUY and self.supports_market_clock:
            try:
                now_reader = getattr(self._inner, "_now", None)
                now = (now_reader() if callable(now_reader)
                       else getattr(clock, "timestamp", None))
                if not isinstance(now, datetime) or now.tzinfo is None:
                    raise ValueError("broker has no fresh timezone-aware submission clock")
                from sentinel.feed import calendar
                opened, closed = calendar.session_window(now.date())
                if isinstance(self._grant, AttendedPaperExecutionGrant):
                    earliest, latest = self._grant.not_before, self._grant.not_after
                    if now.date() != self._grant.effective_session:
                        raise ValueError('attended plan belongs to another session')
                else:
                    from sentinel.automation.model import PaperDebugWindow
                    window = None if self._live else PaperDebugWindow.from_env()
                    config = None
                    if (window is not None or isinstance(self._grant, AutomationExecutionGrant)
                            and self._grant.config_sha256 is not None):
                        from sentinel.automation_runtime import config_from_env
                        config = config_from_env()
                        if (not isinstance(self._grant, AutomationExecutionGrant)
                                or self._grant.operation_scope != "EXECUTE"
                                or self._grant.config_sha256 != config.fingerprint):
                            raise ValueError("submission lacks exact current automation configuration")
                    if window is not None:
                        if not protected or now.date() != window.effective_session:
                            raise ValueError("debug submission requires protected terms in its exact session")
                        earliest, latest = window.not_before, window.not_after
                    else:
                        earliest = opened + timedelta(seconds=60 if protected or market is not None else 0)
                        latest = min(closed, opened + timedelta(seconds=600))
                        if config is not None:
                            execute_at = opened + timedelta(seconds=config.execution_delay_seconds)
                            scheduled_cutoff = execute_at + timedelta(
                                seconds=config.maximum_execution_lateness_seconds)
                            earliest = max(earliest, execute_at)
                            latest = min(latest, scheduled_cutoff)
                if market is not None and notional is None and (quote is None or now.date() != quote.session):
                    raise ValueError("market BUY quote is outside the final regular session")
                if not earliest <= now < latest:
                    detail = (f"increase freshness expired at {latest.isoformat()}; "
                              f"submission time is {now.isoformat()}")
                    if market is not None:
                        raise OrderEvidenceNotReady(
                            f"market BUY refused at final next-open freshness boundary: {detail}")
                    raise ValueError(detail)
                if not self._live:
                    paper_reduction_window = earliest, latest
                if quote is not None:
                    quote_age = now - quote.quoted_at[instrument.security_id]
                    if quote_age > timedelta(seconds=60):
                        raise OpeningPriceNotReady(
                            "executable quote expired during submission authority checks")
                    if market is not None and quote_age < timedelta(0):
                        raise OpeningPriceNotReady(
                            "executable quote is future dated at final submission boundary")
            except OpeningPriceNotReady as exc:
                raise OrderEvidenceNotReady(
                    f'{instrument.symbol}: {type(exc).__name__}: {exc}') from exc
            except PreTransportAuthorityRefused:
                raise
            except Exception as exc:                          # noqa: BLE001
                raise PreTransportAuthorityRefused(
                    "increase refused at final next-open freshness boundary: "
                    f"{type(exc).__name__}: {exc}") from exc
        self._require_selected_buy_terms(side=side, order_terms=order_terms)
        if side is Side.BUY:
            from sentinel.execution.market_buy_policy import MarketBuyPolicy
            from sentinel.execution.target_reprojection import TargetProjectionRefused
            try:
                if MarketBuyPolicy.from_env() != market:
                    raise PreTransportAuthorityRefused("market BUY policy changed during submission checks")
            except TargetProjectionRefused as exc:
                raise PreTransportAuthorityRefused("market BUY policy became invalid") from exc
        return live_permit, paper_reduction_window, rules

    async def asset_rules(self, *, instrument):
        async def read():
            return await self._inner.asset_rules(instrument=instrument)
        return await self._read(BrokerOperation.ASSET_RULES, read)

    async def cancel(self, broker_order_id: str) -> CommandOutcome:
        if (isinstance(self._grant, (PaperPreparationGrant, FencedPaperRecoveryGrant))
                or (isinstance(self._grant, LiveExecutionGrant)
                    and self._grant.operation_scope == "PREPARE")
                or (isinstance(self._grant, AutomationExecutionGrant)
                    and self._grant.operation_scope == "PREPARE")):
            raise PreTransportAuthorityRefused(
                "preparation grant is read-only; cancel refused before "
                "transport")
        permit = None
        if self._live:
            try:
                permit = await self._live_policy.authorize_cancel(self._inner, broker_order_id)
            except PreTransportAuthorityRefused:
                raise
            except Exception as exc:
                raise PreTransportAuthorityRefused(
                    "LIVE owned cancellation authority refused: " + type(exc).__name__) from exc
        await self._authorize_mutation(BrokerOperation.CANCEL)
        if self._live:
            from sentinel.execution.live_transport import _mutation_scope
            with _mutation_scope(permit):
                return await self._inner.cancel(broker_order_id)
        return await self._inner.cancel(broker_order_id)

    async def recent_fills(self, since: datetime) -> Sequence[BrokerFill]:
        async def read():
            return await self._inner.recent_fills(since)

        return await self._read(BrokerOperation.RECENT_FILLS, read)

    async def owned_order_fills(
            self, *, orders: Sequence[BrokerOrder], identity: BrokerAccountIdentity,
            through: datetime) -> Sequence[BrokerFill]:
        if not self.supports_owned_order_fills:
            raise BrokerAuthorityRefused("owned order fill evidence is unavailable")
        if (isinstance(self._grant, FencedPaperRecoveryGrant)
                and (identity.broker != "alpaca"
                     or identity.account_id != self._grant.expected_account
                     or not orders
                     or any((order.client_key, order.broker_order_id)
                            not in self._grant.command_order_ids
                            for order in orders))):
            raise BrokerAuthorityRefused("fenced PAPER recovery fill read is not exact-owned")

        async def read():
            return await self._inner.owned_order_fills(orders=orders, identity=identity, through=through)

        fills = await self._read(BrokerOperation.OWNED_ORDER_FILLS, read)
        if isinstance(self._grant, FencedPaperRecoveryGrant):
            owned = {order.broker_order_id: order.client_key for order in orders}
            if any(fill.broker_order_id not in owned
                   or fill.client_key not in (None, owned[fill.broker_order_id])
                   for fill in fills):
                raise BrokerAuthorityRefused("fenced PAPER recovery received an unrelated native fill")
        return fills


__all__ = [
    "AfterRead", "AutomationExecutionGrant", "BeforeMutation", "BeforeRead",
    "BrokerAuthorityRefused", "BrokerOperation", "ExecutionBrokerGuard", "ExecutionGrant",
    "BrokerAuthorityCheckFailed",
    "GuardedExecutionBroker", "ManualExecutionGrant",
    "AttendedPaperExecutionGrant",
    "FencedPaperRecoveryGrant",
    "PaperPreparationGrant",
    "LiveExecutionGrant",
    "PreTransportAuthorityRefused",
]
