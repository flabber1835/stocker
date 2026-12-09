"""The read-only panel's DATA MODEL. PURE: no DB, no network, no clock reads.

WHY A PURE MODEL BEHIND A ONE-PAGE UI. The panel's whole job is to answer "is
anything silently wrong?", and a renderer that reaches into a database while it
draws cannot be tested against the states worth drawing — a stalled seed, a lost
ownership log, a book that blocked rather than settled. Those are exactly the
states nobody can reproduce on demand. So IO happens in `sources.py`, the shapes
below are built from plain values, and `render.py` only formats them.

THE DESIGN RULE, and it comes from this system's actual failures rather than
from taste:

    THIS SYSTEM'S CHARACTERISTIC FAILURE IS NOT A CRASH. IT IS SOMETHING THAT
    LOOKS HEALTHY.

In one evening: a detached seed that died on a missing dependency read exactly
like a running seed; a stale image emitted a valid-looking hash; a book that
BLOCKS its terminations still completes and still reports a plausible CAGR. A
dashboard that shows the happy numbers larger and the caveats smaller makes
every one of those worse.

So:

    every value carries the time it was last TRUE, not the time it was fetched
    anything past its freshness budget renders STALE rather than plain
    a value that cannot be computed renders UNKNOWN, never 0 and never blank
    performance appears only beside an explicit trial-verification verdict
"""
from __future__ import annotations

from sentinel.panel.review_model import OperatorReview

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
from typing import TYPE_CHECKING, Literal, Mapping, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sentinel.authority.verdict_timing import FRESHNESS as AUTHORITY_VERDICT_FRESHNESS
from sentinel.paper_plan_preview import OpeningEstimate, PlanPreview
from sentinel.panel.retry_status import (
    availability_label,
    posting_wait_deadline,
    protected_day_wait as _protected_day_wait,
    project_cycle_recovery,
    submitted_commands_progress,
)

if TYPE_CHECKING:
    from sentinel.panel.shadow_source_wait import SourceWait


def _bounded_display_decimal(value):
    if value is not None and (value.as_tuple().exponent < -30 or value.adjusted() > 18):
        raise ValueError('display number exceeds finite formatting bounds')
    return value


OPENING_CUTOFF = 'MAX_EXECUTION_LATENESS_EXCEEDED'


class OpeningEvidence(BaseModel):
    """Dated execution metadata; it never certifies holdings or an order."""
    model_config = ConfigDict(extra='forbid', frozen=True, revalidate_instances='always')
    cycle_id: str = Field(min_length=1, max_length=100)
    plan_id: str = Field(min_length=1, max_length=100)
    started_at: datetime
    deadline: datetime
    observation_id: int | None = Field(default=None, ge=1, strict=True)
    terminal_reason: Literal['POST_PLAN_CASH_ACTIVITY_RECONCILED',
                             'MAX_EXECUTION_LATENESS_EXCEEDED'] | None = None
    reconciled_at: datetime | None = None

    @model_validator(mode='after')
    def original_clocks(self):
        if (any(value.utcoffset() != timedelta(0) for value in (self.started_at, self.deadline))
                or not self.started_at < self.deadline):
            raise ValueError('opening evidence lacks original UTC bounds')
        if (self.reconciled_at is not None and (self.reconciled_at.utcoffset() != timedelta(0)
                or self.reconciled_at > self.started_at)):
            raise ValueError('retirement observation does not precede its outcome')
        return self


class OpeningSchedule(BaseModel):
    """Clocks from one cycle and its original scheduled-plan event."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    market_open: datetime
    execution_start: datetime
    recovery_deadline: datetime
    new_order_cutoff: datetime | None = None
    buy_cutoff: datetime | None = None

    @model_validator(mode='after')
    def ordered(self):
        if (any(t.utcoffset() != timedelta(0) for t in
                (self.market_open, self.execution_start, self.recovery_deadline,
                 self.new_order_cutoff, self.buy_cutoff) if t is not None)
                or not self.market_open <= self.execution_start < self.recovery_deadline
                or (self.new_order_cutoff is None) != (self.buy_cutoff is None)
                or self.new_order_cutoff is not None and not (
                    self.execution_start <= self.new_order_cutoff <= self.recovery_deadline
                    and self.market_open <= self.buy_cutoff <= self.new_order_cutoff)):
            raise ValueError("opening schedule is inconsistent")
        return self

    def deadlines(self):
        cutoff = str(self.new_order_cutoff or 'unavailable')
        buy = (f" · opening BUY cutoff {self.buy_cutoff}" if self.buy_cutoff != self.new_order_cutoff else "")
        return (f"new-order cutoff {cutoff}{buy} · "
                f"lifecycle recovery deadline (regular-session close) {self.recovery_deadline}")


def opening_schedule(cycle, events=()):
    if cycle.get('state') not in {'PLAN_READY', 'WAITING_OPEN', 'EXECUTING', 'RECONCILING', 'RETRY_WAIT'}:
        return None
    clocks = dict(market_open=cycle.get('execution_open_at'), execution_start=cycle.get('execute_at'),
                  recovery_deadline=cycle.get('execution_close_at'))
    try:
        saved = OpeningSchedule(**clocks)
    except (ValueError, TypeError):
        return None
    scheduled = [e for e in events if isinstance(e, Mapping) and e.get('from_state') == 'PLAN_READY'
                 and e.get('to_state') == 'WAITING_OPEN']
    if len(scheduled) == 1 and isinstance(detail := scheduled[0].get('detail'), Mapping):
        cutoffs = detail.get('opening_cutoffs')
        if (isinstance(cutoffs, Mapping) and set(cutoffs) == {'new_orders', 'buys'}
                and all(isinstance(value, str) and _historical_wake(value) is not None
                        for value in cutoffs.values())
                and _historical_wake(detail.get('next_wake_at')) == saved.execution_start):
            try:
                return OpeningSchedule(**clocks, new_order_cutoff=cutoffs['new_orders'], buy_cutoff=cutoffs['buys'])
            except (ValueError, TypeError):
                pass
    return saved


AWAITING_PLAN_ADOPTION = 'SAVED · AWAITING VERIFICATION'


class ExecutionRefusal(BaseModel):
    """The current cycle's own recorded reason. This grants no execution authority."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    cycle_id: str = Field(min_length=1, max_length=100)
    plan_id: str = Field(min_length=1, max_length=100)
    code: Literal['ACTIONABLE_DELTA_REMAINS', 'PURCHASES_REQUIRE_DATABASE_ANCHOR']
    detail: str = Field(max_length=500)


class OperationalFact(BaseModel):
    """Closed producer facts for human workflow health, independent of copy."""
    model_config = ConfigDict(extra='forbid', frozen=True, revalidate_instances='always')
    kind: Literal['AUTOMATION_POLICY', 'AUTOMATION_CYCLE', 'CONTROLLER_DECISION',
                  'MARKET_DATA', 'SHADOW_VERIFICATION', 'SHADOW_WORKER',
                  'PAPER_VERIFICATION', 'EXECUTION_PROGRESS', 'EXECUTION_HISTORY',
                  'AUTHORITY', 'ALPACA_ACCOUNT', 'BACKUP_REPORT']
    state: Literal['ENABLED_RELEASED', 'INERT', 'KILLED', 'DISCOVERY_WAIT',
                   'DISCOVERED', 'REFRESHING_DATA', 'PREPARING', 'PLAN_READY',
                   'WAITING_OPEN', 'EXECUTING', 'RECONCILING', 'RETRY_WAIT',
                   'SUCCEEDED', 'BLOCKED', 'MISSED_STATE_ONLY', 'SUPERSEDED',
                   'ADOPTED', 'NOT_ADOPTED', 'PINNED', 'READY', 'NOT_READY',
                   'AWAITING_VERDICT', 'VERIFIED', 'ACTIVE_WORKER',
                   'PENDING', 'CHECKING', 'AWAITING_NEXT_DECISION', 'STOPPED',
                   'HISTORICAL_READINESS_WITHDRAWN', 'ROLLOUT_RENEWAL_PENDING',
                   'ACTIVATION_VERDICT_WITHDRAWN', 'READY_SNAPSHOT', 'NOT_REPORTED', 'CHAIN_CURRENT']
    session: date | None = None
    sessions_behind: int | None = Field(default=None, ge=0, le=2**31-1, strict=True)
    exposure: Decimal | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    opening: OpeningEvidence | None = None
    schedule: OpeningSchedule | None = None
    execution_refusal: ExecutionRefusal | None = Field(default=None, exclude_if=lambda value: value is None)
    backup_objective_at: datetime | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def coherent_fact(self):
        states = {
            'AUTOMATION_POLICY': {'ENABLED_RELEASED', 'INERT', 'KILLED'},
            'AUTOMATION_CYCLE': {'DISCOVERY_WAIT', 'DISCOVERED', 'REFRESHING_DATA',
                'PREPARING', 'PLAN_READY', 'WAITING_OPEN', 'EXECUTING', 'RECONCILING',
                'RETRY_WAIT', 'SUCCEEDED', 'BLOCKED', 'MISSED_STATE_ONLY', 'SUPERSEDED'},
            'CONTROLLER_DECISION': {'ADOPTED', 'NOT_ADOPTED', 'PINNED', 'ROLLOUT_RENEWAL_PENDING'},
            'MARKET_DATA': {'READY', 'NOT_READY', 'AWAITING_VERDICT'},
            'SHADOW_VERIFICATION': {'VERIFIED'},
            'SHADOW_WORKER': {'ACTIVE_WORKER', 'STOPPED', 'NOT_REPORTED'},
            'BACKUP_REPORT': {'NOT_REPORTED', 'CHAIN_CURRENT'},
            'PAPER_VERIFICATION': {'PENDING', 'CHECKING', 'AWAITING_NEXT_DECISION', 'BLOCKED',
                                   'SUPERSEDED', 'HISTORICAL_READINESS_WITHDRAWN'},
            'EXECUTION_PROGRESS': {'EXECUTING', 'RECONCILING', 'AWAITING_NEXT_DECISION'},
            'EXECUTION_HISTORY': {'SUPERSEDED'},
            'AUTHORITY': {'ACTIVATION_VERDICT_WITHDRAWN'},
            'ALPACA_ACCOUNT': {'READY_SNAPSHOT'},
        }
        if self.state not in states[self.kind]:
            raise ValueError('operational state belongs to another producer')
        backup = (self.kind, self.state) == ('BACKUP_REPORT', 'CHAIN_CURRENT')
        if (backup != (self.backup_objective_at is not None)
                or backup and self.backup_objective_at.utcoffset() != timedelta(0)):
            raise ValueError('backup objective belongs to its current recovery-chain fact')
        if self.schedule is not None and self.kind != 'AUTOMATION_CYCLE':
            raise ValueError('opening schedule belongs to its cycle')
        if self.execution_refusal is not None and (self.kind != 'AUTOMATION_CYCLE'
                or self.state not in {'RECONCILING', 'RETRY_WAIT', 'BLOCKED', 'SUPERSEDED'}):
            raise ValueError('recorded execution refusal belongs to its current cycle state')
        cutoff = (self.kind, self.state) == ('PAPER_VERIFICATION', 'SUPERSEDED')
        historical = self.kind == 'EXECUTION_HISTORY' or cutoff
        if ((self.kind == 'EXECUTION_PROGRESS' or historical or self.state == 'AWAITING_NEXT_DECISION')
                != (self.opening is not None)
                or self.opening is not None and (
                    (self.state == 'AWAITING_NEXT_DECISION' or historical)
                        != (self.opening.observation_id is not None))):
            raise ValueError('opening fact lacks its exact producer evidence')
        if (self.opening is not None and (historical
                != (self.opening.terminal_reason is not None and self.opening.reconciled_at is not None)
                or not historical and (self.opening.terminal_reason is not None
                    or self.opening.reconciled_at is not None)
                or cutoff and self.opening.terminal_reason != OPENING_CUTOFF)):
            raise ValueError('historical retirement belongs to its original producer')
        needs_session = (self.kind in {'MARKET_DATA', 'SHADOW_VERIFICATION', 'CONTROLLER_DECISION'}
                         or self.state == 'HISTORICAL_READINESS_WITHDRAWN')
        if ((self.kind == 'MARKET_DATA') != (self.sessions_behind is not None)
                or (self.kind == 'CONTROLLER_DECISION') != (self.exposure is not None)
                or self.kind != 'AUTOMATION_CYCLE' and needs_session != (self.session is not None)):
            raise ValueError('operational fact fields do not match their producer')
        if self.exposure is not None and self.exposure.as_tuple().exponent < -12:
            raise ValueError('controller exposure exceeds its display precision')
        return self

    def require_key(self, key: str) -> None:
        owned = {
            'AUTOMATION_POLICY': {'automation'},
            'AUTOMATION_CYCLE': {'automation_cycle', *(
                'automation_step_'+name for name in
                ('discovery', 'data', 'prepare', 'open', 'transport', 'reconcile', 'complete'))},
            'CONTROLLER_DECISION': {'exposure'}, 'MARKET_DATA': {'feed'},
            'SHADOW_VERIFICATION': {'shadow_verification'},
            'SHADOW_WORKER': {'shadow_worker'},
            'BACKUP_REPORT': {'backup_restore'},
            'PAPER_VERIFICATION': {'paper_reconciliation'},
            'EXECUTION_PROGRESS': {'broker'},
            'EXECUTION_HISTORY': {'trading_run', 'completed_trading_run'},
            'AUTHORITY': {'authority'},
            'ALPACA_ACCOUNT': {'alpaca_account'},
        }
        if key not in owned[self.kind]:
            raise ValueError('operational fact belongs to another row')
        if self.execution_refusal is not None and key != 'automation_cycle':
            raise ValueError('recorded execution refusal belongs to the cycle row')


class PreparationPhase(BaseModel):
    """Display-only observation from the same registered producer."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    phase: Literal['REFERENCES', 'PRICES', 'BUILDING', 'IDENTITY', 'NORMALIZATION',
                   'SEALING', 'VALIDATION', 'CORROBORATION', 'PUBLICATION']
    rows: int | None = Field(default=None, ge=0, lt=10**12, strict=True)
    wait: Literal['DATABASE_LOCK', 'DATABASE_IO', 'DATABASE_SYNC'] | None = None

    @model_validator(mode='after')
    def row_unit(self):
        if self.rows is not None and self.phase not in {'IDENTITY', 'SEALING'}:
            raise ValueError('producer phase does not own an observed row count')
        return self

    @property
    def label(self):
        return {
            'REFERENCES': 'Reading provider references', 'PRICES': 'Acquiring closing prices',
            'BUILDING': 'Preparing the closing candidate', 'IDENTITY': 'Checking market-data identities',
            'NORMALIZATION': 'Normalizing equity prices', 'SEALING': 'Sealing the closing candidate',
            'VALIDATION': 'Checking the closing candidate', 'CORROBORATION': 'Corroborating provider evidence',
            'PUBLICATION': 'Committing closing data',
        }[self.phase]


class PreparationWork(BaseModel):
    """Dated producer progress; it never admits market data or a trading plan."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    job_id: str = Field(min_length=1, max_length=100)
    decision_session: date
    effective_session: date
    state: Literal['ACQUIRING', 'WAIT_SOURCE', 'STAGING', 'VALIDATING',
                   'READY', 'RETRY_WAIT', 'PUBLISHED']
    rows_done: int = Field(ge=0, le=2**63-1, strict=True)
    components_done: int = Field(ge=0, le=2**31-1, strict=True)
    source_rows_done: int | None = Field(default=None, ge=0, le=2**63-1, strict=True)
    final_price_batch_recorded: bool = Field(default=False, strict=True)
    producer_phase: PreparationPhase | None = None
    created_at: datetime
    updated_at: datetime
    last_progress_at: datetime
    observed_at: datetime
    deadline: datetime
    lease_until: datetime | None = None
    owner_registered: bool = Field(strict=True)
    fence: int = Field(ge=0, strict=True)
    next_retry: datetime | None = None

    @model_validator(mode='after')
    def coherent_progress(self):
        if self.components_done == 0 and (self.source_rows_done or self.final_price_batch_recorded):
            raise ValueError('source progress requires a recorded component')
        clocks = (self.created_at, self.updated_at, self.last_progress_at,
                  self.observed_at, self.deadline, self.lease_until, self.next_retry)
        if any(value is not None and value.utcoffset() is None for value in clocks):
            raise ValueError('preparation progress has an unzoned clock')
        if (not self.created_at <= self.updated_at <= self.observed_at + timedelta(seconds=5)
                or not self.created_at <= self.last_progress_at <= self.updated_at
                or not self.created_at < self.deadline
                or self.effective_session <= self.decision_session
                or (self.lease_until is not None
                    and not self.created_at <= self.lease_until <= self.deadline)):
            raise ValueError('preparation progress clocks or sessions disagree')
        if self.producer_phase is not None and not self.active_at(self.observed_at):
            raise ValueError('observed phase requires the original current producer lease')
        return self

    def visible_at(self, now: datetime) -> bool:
        return (now.utcoffset() is not None
                and self.observed_at-timedelta(seconds=5) <= now
                <= self.observed_at+timedelta(seconds=45)
                and (self.state == 'PUBLISHED' or now < self.deadline))

    @property
    def active_until(self) -> datetime | None:
        if (self.state not in {'ACQUIRING', 'STAGING', 'VALIDATING', 'READY'}
                or not self.owner_registered or self.fence <= 0
                or self.lease_until is None):
            return None
        return min(self.lease_until, self.deadline,
                   self.observed_at+timedelta(seconds=45))

    def active_at(self, now: datetime) -> bool:
        bound = self.active_until
        return self.visible_at(now) and bound is not None and now < bound

    def recorded_counts(self) -> str:
        source_rows = self.source_rows_done
        if source_rows is None and self.state == 'ACQUIRING':
            source_rows = self.rows_done
        parts = []
        if source_rows is not None:
            parts.append(f'{source_rows:,} source records checkpointed')
        parts.append(f'{self.components_done:,} source components recorded')
        if self.state == 'STAGING':
            parts.append(f'{self.rows_done:,} rows staged')
        if self.producer_phase is not None:
            phase = self.producer_phase
            if phase.rows is not None:
                unit = 'price records scanned' if phase.phase == 'IDENTITY' else 'equity prices normalized'
                parts.append(f'{phase.rows:,} {unit}')
            if phase.wait:
                parts.append({'DATABASE_LOCK': 'database lock wait observed',
                              'DATABASE_IO': 'database I/O wait observed',
                              'DATABASE_SYNC': 'database synchronization wait observed'}[phase.wait])
        return ' · '.join(parts)


class ShadowHolding(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    security_id: str = Field(min_length=1, max_length=100)
    ticker: str = Field(min_length=1, max_length=40)
    quantity: Decimal = Field(gt=0, allow_inf_nan=False)
    raw_close: Optional[Decimal] = Field(default=None, gt=0, allow_inf_nan=False)
    value: Optional[Decimal] = Field(default=None, ge=0, allow_inf_nan=False)
    weight: Optional[Decimal] = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    _number_bound = field_validator('quantity', 'raw_close', 'value', 'weight')(_bounded_display_decimal)


class ShadowSlot(BaseModel):
    """One canonical model slot; these quantities are never broker positions."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    slot_id: int = Field(ge=0, le=99, strict=True)
    state: Literal['OCCUPIED', 'COOLING', 'RESERVED', 'READY']
    security_id: str | None = Field(default=None, min_length=1, max_length=100)
    ticker: str | None = Field(default=None, min_length=1, max_length=40)
    model_quantity: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    cooldown_elapsed: int | None = Field(default=None, ge=0, strict=True)
    cooldown_remaining: int | None = Field(default=None, ge=0, strict=True)
    cooldown_total: int = Field(gt=0, le=1000, strict=True)
    exit_pending: bool = False
    exit_reason: str | None = Field(default=None, min_length=1, max_length=100)
    _number_bound = field_validator('model_quantity')(_bounded_display_decimal)

    @model_validator(mode='after')
    def coherent_slot(self):
        if self.state == 'COOLING':
            if (self.cooldown_elapsed is None or self.cooldown_remaining is None
                    or self.cooldown_elapsed >= self.cooldown_total
                    or self.cooldown_remaining != self.cooldown_total-self.cooldown_elapsed):
                raise ValueError('slot cooldown arithmetic is inconsistent')
        elif self.cooldown_elapsed is not None or self.cooldown_remaining is not None:
            raise ValueError('non-cooling slot carries cooldown counters')
        if self.state in {'OCCUPIED', 'RESERVED'}:
            if self.security_id is None or self.ticker is None:
                raise ValueError('owned or reserved slot lacks its identity')
        elif self.security_id is not None or self.ticker is not None:
            raise ValueError('empty slot carries a holding identity')
        if (self.state == 'OCCUPIED') != (self.model_quantity is not None):
            raise ValueError('slot quantity and ownership disagree')
        if self.exit_pending and self.state != 'OCCUPIED':
            raise ValueError('empty slot cannot have a pending exit')
        if self.exit_reason is not None and not self.exit_pending:
            raise ValueError('slot exit reason has no pending exit')
        return self


class CashPostingOverview(BaseModel):
    """Amounts at the execution writer's last cash reconciliation."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    credit: Decimal = Field(ge=0, allow_inf_nan=False)
    reserved_debit: Decimal = Field(ge=0, allow_inf_nan=False)
    funding_ceiling: Decimal = Field(ge=0, allow_inf_nan=False)
    observed_at: datetime
    _bounds = field_validator('credit', 'reserved_debit', 'funding_ceiling')(_bounded_display_decimal)

    @model_validator(mode='after')
    def valid_observation(self):
        if self.observed_at.utcoffset() is None or not (self.credit or self.reserved_debit):
            raise ValueError('cash posting detail needs dated, outstanding activity')
        return self


class InferredFeeOverview(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    debit: Decimal = Field(gt=0, le=Decimal('0.02'), allow_inf_nan=False)
    business_day: date
    recorded_at: datetime
    confirmed: bool = False

    @model_validator(mode='after')
    def dated(self):
        if self.recorded_at.utcoffset() is None or self.debit not in {Decimal('0.01'), Decimal('0.02')}:
            raise ValueError('inferred fee display needs exact dated policy amount')
        return self


class PaperAccountOverview(BaseModel):
    """Recorded native paper balance, with its producer's original clock."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    account_id: str = Field(min_length=1, max_length=100)
    equity: Decimal = Field(gt=0, allow_inf_nan=False)
    cash: Decimal = Field(ge=0, allow_inf_nan=False)
    buying_power: Decimal = Field(ge=0, allow_inf_nan=False)
    observed_at: datetime
    cash_posting: CashPostingOverview | None = None
    inferred_fee: InferredFeeOverview | None = None
    _number_bound = field_validator('equity', 'cash', 'buying_power')(_bounded_display_decimal)

    @model_validator(mode='after')
    def coherent_account(self):
        if self.observed_at.utcoffset() is None:
            raise ValueError('account observation has no timezone')
        if self.cash > self.equity:
            raise ValueError('cash exceeds long-only account equity')
        return self


class PaperOrderOutcome(BaseModel):
    """Exact account-bound command fact, without inventing a native reason."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    security_id: str = Field(min_length=1, max_length=100)
    ticker: str = Field(min_length=1, max_length=40)
    client_key: str = Field(min_length=1, max_length=100)
    broker_order_id: str = Field(min_length=1, max_length=100)
    side: Literal['BUY', 'SELL']
    quantity: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    notional: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    filled_quantity: Decimal = Field(ge=0, allow_inf_nan=False)
    state: Literal['PLANNED', 'SEND_PENDING', 'ACKNOWLEDGED', 'UNKNOWN',
                   'PARTIALLY_FILLED', 'FILLED', 'CANCEL_PENDING', 'CANCELLED',
                   'REJECTED', 'SUPERSEDED']
    observed_at: datetime
    _number_bound = field_validator('quantity', 'notional', 'filled_quantity')(_bounded_display_decimal)

    @model_validator(mode='after')
    def coherent_order(self):
        if self.observed_at.utcoffset() is None:
            raise ValueError('order evidence has no timezone')
        if (self.quantity is None) == (self.notional is None) or (self.notional is not None and self.side != 'BUY'):
            raise ValueError('order requires exactly one requested quantity or BUY notional')
        if self.quantity is not None and self.filled_quantity > self.quantity:
            raise ValueError('order overfilled its quantity')
        if self.state == 'FILLED' and (self.filled_quantity == 0 or (
                self.quantity is not None and self.filled_quantity != self.quantity)):
            raise ValueError('filled order quantity is incomplete')
        if self.state == 'PARTIALLY_FILLED' and (self.filled_quantity <= 0 or (
                self.quantity is not None and self.filled_quantity >= self.quantity)):
            raise ValueError('partial order lacks a partial fill')
        return self


class RunOrder(PaperOrderOutcome):
    broker_order_id: str | None = Field(default=None, min_length=1, max_length=100)
    filled_average_price: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    order_terms: dict
    _price_bound = field_validator('filled_average_price')(_bounded_display_decimal)

    @model_validator(mode='after')
    def coherent_terms(self):
        from sentinel.execution.contract import OrderTerms
        if OrderTerms.from_dict(self.order_terms).to_dict() != self.order_terms:
            raise ValueError('recorded order terms are not canonical')
        if self.filled_quantity > 0 and self.filled_average_price is None:
            raise ValueError('confirmed fills lack an average price')
        if self.state in {'ACKNOWLEDGED','PARTIALLY_FILLED','FILLED'} and not self.broker_order_id:
            raise ValueError('confirmed order progress lacks a native order identity')
        return self


class PurchaseAllocation(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    security_id: str
    budget: Decimal = Field(ge=0, allow_inf_nan=False)
    acquired_quantity: Decimal = Field(ge=0, allow_inf_nan=False)
    remaining_budget: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    status: str


class UnsentOpeningDelta(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    side: Literal['BUY', 'SELL']
    quantity: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    notional: Decimal | None = Field(default=None, ge=1, allow_inf_nan=False)
    _number_bound = field_validator('quantity', 'notional')(_bounded_display_decimal)

    @model_validator(mode='after')
    def units(self):
        if ((self.quantity is None) == (self.notional is None)
                or self.notional is not None and self.side != 'BUY'):
            raise ValueError('unsent opening delta has ambiguous units')
        return self


class TradingRun(BaseModel):
    """Dated intent and durable execution progress, never permission to trade."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    intent: PlanPreview
    state: Literal['PLAN_READY', 'WAITING_OPEN', 'EXECUTING', 'RECONCILING',
                   'RETRY_WAIT', 'SUCCEEDED', 'FAILED', 'ABANDONED', 'SUPERSEDED']
    updated_at: datetime
    completed_at: datetime | None = None
    orders: list[RunOrder] = Field(default_factory=list, max_length=100)
    purchase_allocations: list[PurchaseAllocation] = Field(default_factory=list, max_length=100)
    below_whole_share: dict[str, OpeningEstimate] = Field(default_factory=dict, max_length=100)
    unsent_at_cutoff: dict[str, UnsentOpeningDelta] = Field(default_factory=dict, max_length=100)

    def callback_order_states_known(self) -> bool:
        states = {'ACKNOWLEDGED', 'PARTIALLY_FILLED', 'FILLED'}
        if self.state == 'EXECUTING':
            states.update({'PLANNED', 'SEND_PENDING'})
        return all(order.state in states for order in self.orders)

    def required_sales_filled(self) -> bool:
        """Every saved sale must have its complete, confirmed command fills."""
        for leg in self.intent.legs:
            if leg.action != 'SELL':
                continue
            orders = [order for order in self.orders
                      if order.security_id == leg.security_id and order.side == 'SELL']
            if (leg.change_quantity is None or leg.change_quantity >= 0 or not orders
                    or any(order.state != 'FILLED' or order.quantity is None
                           or order.filled_quantity != order.quantity for order in orders)
                    or sum((order.filled_quantity for order in orders), Decimal(0))
                        != -leg.change_quantity):
                return False
        return True

    @model_validator(mode='after')
    def coherent_progress(self):
        if any(value is not None and value.utcoffset() is None
               for value in (self.updated_at, self.completed_at)):
            raise ValueError('trading progress has no timezone')
        if len({order.client_key for order in self.orders}) != len(self.orders):
            raise ValueError('duplicate current-run command')
        if self.state=='SUCCEEDED' and (self.completed_at is None
                or self.completed_at < self.intent.execute_at):
            raise ValueError('successful trading run lacks its dated completion')
        if not {order.security_id for order in self.orders} <= {
                leg.security_id for leg in self.intent.legs}:
            raise ValueError('current-run command has no saved intent')
        if self.below_whole_share:
            openings = {leg.security_id for leg in self.intent.legs
                        if leg.action == 'BUY' and leg.opening_dollars is not None}
            if (self.state != 'SUCCEEDED' or not self.below_whole_share.keys() <= openings
                    or self.below_whole_share.keys() & {order.security_id for order in self.orders}
                    or any(item.shares != 0 for item in self.below_whole_share.values())):
                raise ValueError('recorded skip lacks its matching unsubmitted opening intent')
        if self.unsent_at_cutoff and (
                self.state != 'SUPERSEDED' or self.completed_at is None
                or not self.unsent_at_cutoff.keys() <= {leg.security_id for leg in self.intent.legs}
                or any(order.state not in {'FILLED', 'CANCELLED', 'REJECTED', 'SUPERSEDED'}
                       and not (order.state == 'PLANNED' and order.side == 'BUY'
                           and order.security_id in self.unsent_at_cutoff
                           and self.unsent_at_cutoff[order.security_id].side == 'BUY'
                           and order.broker_order_id is None
                           and order.filled_quantity == 0)
                       for order in self.orders)):
            raise ValueError('unsent opening deltas lack a matching terminal run')
        return self


class ShadowBook(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    session: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    cash: Decimal = Field(ge=0, allow_inf_nan=False)
    receivables: Decimal = Field(ge=0, allow_inf_nan=False)
    nav: Decimal = Field(gt=0, allow_inf_nan=False)
    pending_operations: int = Field(ge=0, le=10000)
    holdings: list[ShadowHolding] = Field(max_length=100)
    slots: list[ShadowSlot] = Field(default_factory=list, max_length=100)
    _number_bound = field_validator('cash', 'receivables', 'nav')(_bounded_display_decimal)

    @model_validator(mode='after')
    def coherent_values(self):
        if self.slots and sorted(item.slot_id for item in self.slots) != list(range(len(self.slots))):
            raise ValueError('canonical slot identities are missing or duplicated')
        identities = [item.security_id for item in self.holdings]
        if len(identities) != len(set(identities)):
            raise ValueError('duplicate canonical holding')
        for item in self.holdings:
            if item.raw_close is None:
                if item.value is not None or item.weight is not None:
                    raise ValueError('unpriced holding has a value or weight')
            elif (item.value != item.quantity * item.raw_close
                  or item.weight is None
                  or abs(item.weight-item.value/self.nav) > Decimal('1e-25')):
                raise ValueError('holding arithmetic is inconsistent')
        if (all(item.value is not None for item in self.holdings)
                and abs(self.cash+self.receivables
                        +sum((item.value for item in self.holdings), Decimal(0))-self.nav)
                    > Decimal('0.02')):
            raise ValueError('canonical holdings, cash and receivables disagree with book value')
        return self


class ShadowProjectionBasis(BaseModel):
    """Authenticated display inputs; never a restorable strategy state."""
    model_config = ConfigDict(extra='forbid', frozen=True)
    session: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    observed_at: datetime
    target_core_exposure: Decimal = Field(ge=0, le=1, allow_inf_nan=False)
    slots_used: int = Field(ge=0, le=100, strict=True)
    slots_total: int = Field(ge=0, le=100, strict=True)
    nav: Decimal = Field(gt=0, allow_inf_nan=False)
    cash: Decimal = Field(ge=0, allow_inf_nan=False)
    blocked: bool = Field(strict=True)
    unresolved: int = Field(ge=0, strict=True)
    carried: int = Field(ge=0, strict=True)
    pending: int = Field(ge=0, strict=True)

    @model_validator(mode='after')
    def coherent(self):
        if self.observed_at.utcoffset() != timedelta(0) or self.slots_used > self.slots_total:
            raise ValueError('shadow display basis is inconsistent')
        return self


class BackupMaintenanceProgress(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, strict=True)
    schema_version: Literal['sentinel.backup-maintenance-progress/1'] = Field(alias='schema')
    attempt: str = Field(pattern=r'^[0-9a-f]{32}$')
    started_at: int
    deadline: int
    system_identifier: str = Field(pattern=r'^[1-9][0-9]{0,19}$')
    image: str = Field(pattern=r'^(?:[A-Za-z0-9][A-Za-z0-9._/:-]*@)?sha256:[0-9a-f]{64}$')
    predecessor_base: str = Field(pattern=r'^base-\d{8}T\d{6}Z$')
    base_backup: str = Field(pattern=r'^base-\d{8}T\d{6}Z$')
    phase: Literal['BASE_BACKUP', 'VERIFY_RESTORE', 'VERIFY_CHAIN', 'COMPLETE', 'FAILED']

from sentinel.operational_status import (
    FAIL,
    OK,
    PENDING,
    UNKNOWN,
    WARN,
    RecoveryEvidence,
    effective_status,
)

#: Performance is permitted only inside the versioned trial-verification
#: projection.  Kept as a compatibility name so old callers fail visibly if
#: they still expect the former condition-only contract.
NO_PERFORMANCE_HERE = False

MAXIMUM_FUTURE_SKEW = timedelta(seconds=5)

_STATUS_RANK = {OK: 0, PENDING: 1, WARN: 2, FAIL: 3, UNKNOWN: 3}

TRIAL_ROW_KEYS = frozenset({
    "trial_verification", "actual_account", "trial_return",
    "trial_drawdown", "trial_annualized", "trial_intent",
})

SHADOW_ROW_KEYS = frozenset({
    "shadow_verification", "shadow_nav", "shadow_return",
})

FINANCIAL_AUTHORITY_ROW_KEYS = TRIAL_ROW_KEYS | SHADOW_ROW_KEYS
# Verification verdicts are current safety facts.  The numeric P/L/account
# projections remain informational for operational health, but a withdrawn
# trial/shadow verification must be able to turn the headline red.
OPERATIONAL_INFORMATIONAL_ROW_KEYS = (
    FINANCIAL_AUTHORITY_ROW_KEYS
    - {"trial_verification", "shadow_verification"})


@dataclass(frozen=True)
class Row:
    """One line of the panel.

    `as_of` is when the underlying fact was last TRUE — not when this object was
    built. A row assembled at 22:47 from a feed whose clock froze at 22:08 is a
    22:08 row, and rendering it with the build time would turn a stall into a
    reassurance. That mistake is precisely what `feed-status` prints a warning
    about, and a UI has more room to make it.
    """
    key: str
    label: str
    value: str
    status: str = OK
    detail: str = ""
    as_of: Optional[datetime] = None
    #: How old this row's fact may be before it reads STALE. None = timeless
    #: (an ownership event is true until superseded; a feed frontier is not).
    freshness: Optional[timedelta] = None
    #: Required-current facts fail red when stale unless a bounded reviewed
    #: recovery is durably active. Historical/informational rows leave this
    #: false and retain the old visible-staleness behavior.
    required_current: bool = False
    recovery: Optional[RecoveryEvidence] = None
    #: Producer-derived validity boundary. This is preferred over an elapsed
    #: duration when the next durable cycle/session deadline is known.
    valid_until: Optional[datetime] = None
    shadow_book: Optional[ShadowBook] = None
    shadow_projection: Optional[ShadowProjectionBasis] = None
    paper_plan: Optional[PlanPreview] = None
    paper_account: Optional[PaperAccountOverview] = None
    order_outcomes: list[PaperOrderOutcome] = field(default_factory=list)
    trading_run: Optional[TradingRun] = None
    #: A typed display fact; copy changes cannot grant scheduled readiness.
    paper_alignment: Optional[str] = None
    #: Only the signed, scope-bound missed-open witness may name this next
    #: decision. A worker poll is not a trading decision.
    next_eligible_decision_at: Optional[datetime] = None
    #: Exact retained trial reasons; the failed financial verdict itself is
    #: immutable and must not be inferred from a shortened display value.
    trial_reason_codes: tuple[str, ...] = ()
    #: Exact saved broker/journal counts. The display copy is never parsed to
    #: establish a hazard-free idle state.
    broker_working_orders: Optional[int] = None
    broker_active_commands: Optional[int] = None
    broker_uncertain_commands: Optional[int] = None
    preparation: Optional[PreparationWork] = None
    source_publication_version: Optional[int] = None
    source_session: Optional[str] = None
    feed_readiness: Optional[Literal['AWAITING_VERDICT']] = None
    operational_fact: OperationalFact | None = None

    def __post_init__(self):
        if self.operational_fact is not None:
            object.__setattr__(self, 'operational_fact', OperationalFact.model_validate(self.operational_fact))
            self.operational_fact.require_key(self.key)

    def staleness(self, now: datetime) -> Optional[timedelta]:
        return None if self.as_of is None else now - self.as_of

    def is_stale(self, now: datetime) -> bool:
        if self.valid_until is not None:
            return now > self.valid_until
        if self.as_of is None or self.freshness is None:
            return False
        return (now - self.as_of) > self.freshness

    def is_future(self, now: datetime) -> bool:
        return (self.as_of is not None
                and self.as_of - now > MAXIMUM_FUTURE_SKEW)

    def effective_status(self, now: datetime) -> str:
        """Apply the shared operator recoverability policy."""
        if (self.operational_fact is not None
                and (self.operational_fact.kind, self.operational_fact.state)
                    == ('BACKUP_REPORT', 'CHAIN_CURRENT')):
            if not self.has_current_backup_chain(now):
                return FAIL
            return WARN if self.status == WARN or now > self.operational_fact.backup_objective_at else OK
        if self.paper_alignment in {'SCHEDULED_WITH_HISTORY', 'COMPLETED_WITH_HISTORY'}:
            if (self.paper_alignment == 'COMPLETED_WITH_HISTORY'
                    and (not isinstance(self.as_of, datetime)
                         or self.as_of.utcoffset() != timedelta(0))):
                return FAIL
            if (self.key != 'paper_reconciliation' or self.status != WARN
                    or self.required_current is not True or self.recovery is not None
                    or not isinstance(self.valid_until, datetime)
                    or self.valid_until.utcoffset() != timedelta(0)
                    or self.is_future(now) or self.is_stale(now)):
                return FAIL
            if (self.paper_alignment == 'COMPLETED_WITH_HISTORY'
                    and (self.valid_until <= self.as_of or now >= self.valid_until)):
                return FAIL
            return WARN
        if self.paper_alignment == 'PRIOR_CYCLE_FAILED':
            if (self.key != 'paper_reconciliation' or self.status != WARN
                    or not isinstance(self.valid_until,datetime)
                    or self.valid_until.utcoffset() != timedelta(0)
                    or self.is_future(now) or self.is_stale(now)):
                return FAIL
            return WARN
        if self.paper_alignment in {'MISSED_OPEN_UNATTENDED', 'MISSED_OPEN_BUY_ONLY'}:
            recovery = self.recovery
            if (self.key != 'paper_reconciliation' or self.status != WARN
                    or self.paper_alignment == 'MISSED_OPEN_BUY_ONLY' and (
                        self.operational_fact is None
                        or (self.operational_fact.kind, self.operational_fact.state)
                            != ('PAPER_VERIFICATION', 'AWAITING_NEXT_DECISION')
                        or self.operational_fact.opening is None)
                    or not self.required_current or recovery is None
                    or recovery.phase != 'AWAITING_NEXT_DECISION'
                    or not recovery.active(now) or self.valid_until != recovery.deadline
                    or not isinstance(self.valid_until, datetime)
                    or self.valid_until.utcoffset() != timedelta(0)
                    or not isinstance(self.as_of, datetime)
                    or self.as_of.utcoffset() != timedelta(0)
                    or not isinstance(self.next_eligible_decision_at, datetime)
                    or self.next_eligible_decision_at.utcoffset() != timedelta(0)
                    or not self.as_of <= now < self.valid_until
                    or not now < self.next_eligible_decision_at):
                return FAIL
            return WARN
        return effective_status(
            self.status, stale=self.is_stale(now), future=self.is_future(now),
            required_current=self.required_current, recovery=self.recovery,
            now=now)

    def has_current_backup_chain(self, now: datetime) -> bool:
        """Dated producer proof; a daily maintenance objective is not its expiry."""
        fact = self.operational_fact
        return (self.key == 'backup_restore' and fact is not None
            and (fact.kind, fact.state) == ('BACKUP_REPORT', 'CHAIN_CURRENT')
            and self.status in {OK, WARN} and self.required_current is True and self.recovery is None
            and isinstance(self.as_of, datetime) and self.as_of.utcoffset() == timedelta(0)
            and isinstance(self.valid_until, datetime) and self.valid_until.utcoffset() == timedelta(0)
            and self.as_of < self.valid_until and not self.is_future(now) and not self.is_stale(now))

    def can_show_shadow_book(self, now: datetime) -> bool:
        """Use the same authenticated holdings boundary in JSON and HTML."""
        status = self.effective_status(now)
        return self.shadow_book is not None and (
            status == OK or (
                self.status == WARN and status == WARN and self.required_current
                and self.recovery is not None
                and self.recovery.phase == 'SOURCE_FRONTIER'
                and self.recovery.active(now)))

    def can_show_preparation(self, now: datetime) -> bool:
        return (self.key == 'ingest' and self.preparation is not None
                and self.preparation.visible_at(now)
                and self.effective_status(now) not in {FAIL, UNKNOWN}
                and not self.is_stale(now) and not self.is_future(now))

    def can_show_trading_run(self, now: datetime) -> bool:
        return (self.trading_run is not None and not self.is_future(now)
                and (self.key != 'completed_trading_run' or self.trading_run.state == 'SUCCEEDED'
                     or self.has_opening_cutoff(now))
                and (not self.trading_run.unsent_at_cutoff or self.has_opening_cutoff(now))
                and not self.is_stale(now)
                and self.trading_run.intent.effective_session ==
                    now.astimezone(ZoneInfo('America/New_York')).date()
                and all(value is None or value <= now+MAXIMUM_FUTURE_SKEW for value in (
                    self.trading_run.updated_at,self.trading_run.completed_at,
                    self.trading_run.intent.created_at,self.trading_run.intent.observation_at))
                and all(item.observed_at <= now+MAXIMUM_FUTURE_SKEW
                        for item in self.trading_run.orders))

    def has_opening_cutoff(self, now: datetime) -> bool:
        fact, run = self.operational_fact, self.trading_run
        opening = fact.opening if fact is not None else None
        return bool(self.key in {'trading_run', 'completed_trading_run'} and not self.required_current
            and run is not None and run.state == 'SUPERSEDED' and run.unsent_at_cutoff
            and fact is not None and (fact.kind, fact.state) == ('EXECUTION_HISTORY', 'SUPERSEDED')
            and opening is not None and opening.terminal_reason == OPENING_CUTOFF
            and (run.intent.cycle_id, run.intent.plan_id) == (opening.cycle_id, opening.plan_id)
            and run.updated_at == self.as_of == opening.started_at
            and self.valid_until == opening.deadline and opening.started_at <= now < opening.deadline)

    def awaiting_plan_adoption(self, now: datetime) -> bool:
        return (self.key == 'paper_plan' and self.status == PENDING and self.value == AWAITING_PLAN_ADOPTION
                and self.paper_plan is None and self.as_of is not None and self.valid_until is not None
                and self.as_of <= now < self.valid_until)

    def can_show_paper_plan(self, now: datetime) -> bool:
        """A saved future intent is distinct from today's execution evidence."""
        return (self.paper_plan is not None and self.effective_status(now) == OK
                and self.paper_plan.execute_at > now
                and all(value is None or value <= now + MAXIMUM_FUTURE_SKEW
                        for value in (self.paper_plan.created_at,
                                      self.paper_plan.observation_at)))

    def can_show_paper_account(self, now: datetime) -> bool:
        status = self.effective_status(now)
        market_wait = (self.key == 'alpaca_account' and status == WARN
                       and self.recovery is not None
                       and self.recovery.phase == MARKET_BUY_OBSERVATION
                       and self.recovery.active(now))
        return (self.paper_account is not None and (status == OK or market_wait)
                and self.paper_account.observed_at <= now + MAXIMUM_FUTURE_SKEW)

    def visible_order_outcomes(self, now: datetime) -> list[PaperOrderOutcome]:
        if self.effective_status(now) != OK:
            return []
        return [item for item in self.order_outcomes
                if item.observed_at <= now + MAXIMUM_FUTURE_SKEW]


def observed_opening_cutoff(row: Row, *, now: datetime) -> bool:
    """A verified negative run outcome is an observation, not an observer failure."""
    fact = row.operational_fact
    opening = fact.opening if fact is not None else None
    return bool(row.key == 'paper_reconciliation' and row.status == FAIL
        and row.recovery is None and row.paper_alignment is None
        and fact is not None and (fact.kind, fact.state) == ('PAPER_VERIFICATION', 'SUPERSEDED')
        and opening is not None and opening.terminal_reason == OPENING_CUTOFF
        and row.as_of == opening.started_at and row.valid_until == opening.deadline
        and opening.started_at <= now < opening.deadline)


def activation_fee_paper_pending(row: Row) -> bool:
    """A bounded withdrawal can be successfully observed without PAPER readiness."""
    fact = row.operational_fact
    return (row.key == 'paper_reconciliation' and row.status == PENDING
            and row.required_current and row.paper_alignment is None and row.recovery is None
            and fact is not None
            and (fact.kind, fact.state) == ('PAPER_VERIFICATION', 'HISTORICAL_READINESS_WITHDRAWN')
            and row.as_of is not None and row.valid_until is not None
            and row.as_of.utcoffset() == row.valid_until.utcoffset() == timedelta(0)
            and row.as_of < row.valid_until)


def historical_skip_subject(current: Row | None, *, now: datetime) -> bool:
    """The signed immutable outcome owns its original historical lifetime."""
    history = current.operational_fact if current is not None else None
    run = current.trading_run if current is not None else None
    return bool(history is not None and history.kind == 'EXECUTION_HISTORY'
        and history.state == 'SUPERSEDED' and history.opening is not None
        and history.opening.terminal_reason == 'POST_PLAN_CASH_ACTIVITY_RECONCILED'
        and history.opening.reconciled_at is not None and run is not None
        and run.state == 'SUPERSEDED' and current.status == WARN and not current.required_current
        and (run.intent.cycle_id, run.intent.plan_id) == (history.opening.cycle_id, history.opening.plan_id)
        and run.updated_at == history.opening.started_at and current.as_of == run.updated_at
        and run.intent.execute_at <= history.opening.reconciled_at <= run.updated_at <= now < history.opening.deadline
        and all(order.state in {'FILLED', 'CANCELLED'} for order in run.orders))


def resolved_skip_transport(row: Row, current: Row, paper: Row | None = None) -> bool:
    """An exact later clean retirement resolves, without restamping, this event."""
    historical, positive = current.operational_fact, paper.operational_fact if paper is not None else None
    run = current.trading_run
    return bool(row.key == 'automation_step_transport'
        and (row.required_current or row.status == WARN and row.value == 'INTERRUPTED · RECONCILED · PLAN SKIPPED')
        and ((row.status == FAIL and row.value == 'INTERRUPTED · OUTCOME UNVERIFIED')
             or (row.status == WARN and row.value == 'INTERRUPTED · RECONCILED · PLAN SKIPPED'))
        and row.operational_fact is not None and row.operational_fact.kind == 'AUTOMATION_CYCLE'
        and row.operational_fact.state == 'SUPERSEDED'
        and historical is not None and historical.kind == 'EXECUTION_HISTORY'
        and historical.state == 'SUPERSEDED' and historical.opening is not None
        and historical.opening.terminal_reason == 'POST_PLAN_CASH_ACTIVITY_RECONCILED'
        and historical.opening.reconciled_at is not None
        and (paper is None or positive is not None and positive.kind == 'PAPER_VERIFICATION'
            and positive.state == 'AWAITING_NEXT_DECISION' and positive.opening is not None
            and all(getattr(historical.opening, key) == getattr(positive.opening, key)
                    for key in ('cycle_id', 'plan_id', 'observation_id', 'started_at')))
        and run is not None and run.state == 'SUPERSEDED'
        and (run.intent.cycle_id, run.intent.plan_id) ==
            (historical.opening.cycle_id, historical.opening.plan_id)
        and run.updated_at == historical.opening.started_at
        and row.as_of is not None
        and run.intent.execute_at <= row.as_of <= historical.opening.reconciled_at <= run.updated_at
        and all(order.state in {'FILLED', 'CANCELLED'} for order in run.orders))


def checking_paper_row(row: Row | None, *, now: datetime) -> bool:
    """Existing bounded check admission; it is no completed financial verdict."""
    fact = row.operational_fact if row is not None else None
    recovery = row.recovery if row is not None else None
    return bool(row is not None and row.key == 'paper_reconciliation'
        and fact is not None and fact.kind == 'PAPER_VERIFICATION' and fact.state == 'CHECKING'
        and row.paper_alignment is None and row.required_current
        and row.status == row.effective_status(now) == WARN and not row.is_future(now)
        and recovery is not None and recovery.phase == 'FINANCIAL_VERIFICATION'
        and recovery.automatic and not recovery.operator_required and recovery.active(now)
        and row.valid_until == recovery.deadline and row.valid_until is not None and now < row.valid_until)


def project_retirement_history(rows: list[Row], *, now: datetime) -> list[Row]:
    """A current recheck cannot revoke a separately proved immutable resolution."""
    by_key = {row.key:row for row in rows}
    current, cycle = by_key.get('trading_run'), by_key.get('automation_cycle')
    if len(by_key) != len(rows) or not historical_skip_subject(current, now=now):
        return rows
    history = current.operational_fact.opening
    run = current.trading_run
    broker, account, paper = (by_key.get(key) for key in ('broker','alpaca_account','paper_reconciliation'))
    candidate = broker.operational_fact if broker is not None else None
    idle_subject = (candidate is not None and candidate.kind == 'EXECUTION_PROGRESS'
        and candidate.state == 'AWAITING_NEXT_DECISION' and candidate.opening is not None
        and all(getattr(candidate.opening,key) == getattr(history,key)
                for key in ('cycle_id','plan_id','observation_id','started_at')))
    replacements = {current.key:replace(current,valid_until=history.deadline,recovery=None)}
    if (cycle is None or cycle.operational_fact is None or cycle.operational_fact.kind != 'AUTOMATION_CYCLE'
            or cycle.operational_fact.state != 'SUPERSEDED' or cycle.as_of != run.updated_at
            or cycle.status not in {FAIL,WARN} or candidate is not None and not idle_subject):
        return [replacements.get(row.key,row) for row in rows]
    for key in ('automation_cycle','automation_step_transport','automation_step_reconcile','automation_step_complete'):
        row = by_key.get(key)
        resolved = row is not None and resolved_skip_transport(row,current)
        if (row is None or row.status not in {FAIL,WARN} or row.operational_fact is None
                or row.operational_fact.kind != 'AUTOMATION_CYCLE' or row.operational_fact.state != 'SUPERSEDED'
                or not (row.as_of == run.updated_at or resolved)):
            continue
        value = ('WAITING FOR NEXT DECISION · PLAN SKIPPED' if key == 'automation_cycle' else
            'INTERRUPTED · RECONCILED · PLAN SKIPPED' if resolved
            else 'PLAN SKIPPED · CASH ACTIVITY RECONCILED')
        replacements[key] = replace(row,value=value,status=WARN,required_current=False,
            valid_until=history.deadline,recovery=None)
    if (checking_paper_row(paper,now=now) and idle_subject
            and now < candidate.opening.deadline <= history.deadline
            and broker.status == OK and broker.as_of is not None and not broker.is_future(now)
            and history.reconciled_at <= broker.as_of <= history.started_at
            and account is not None and account.can_show_paper_account(now) and not account.is_future(now)
            and account.valid_until is not None and now < account.valid_until):
        replacements['broker'] = replace(broker,valid_until=candidate.opening.deadline,recovery=None)
    return [replacements.get(row.key,row) for row in rows]


def project_opening_rows(rows: list[Row], *, now: datetime) -> list[Row]:
    """Join independently admitted clean retirement with exact runtime identity."""
    rows = project_retirement_history(rows,now=now)
    by_key = {row.key: row for row in rows}
    if len(by_key) != len(rows):
        return rows
    paper, broker, cycle, current = (by_key.get(key) for key in (
        'paper_reconciliation', 'broker', 'automation_cycle', 'trading_run'))
    fact = paper.operational_fact if paper is not None else None
    candidate = broker.operational_fact if broker is not None else None
    run = current.trading_run if current is not None else None
    if (fact is None or fact.kind != 'PAPER_VERIFICATION' or fact.state != 'AWAITING_NEXT_DECISION'
            or candidate is None or candidate.kind != 'EXECUTION_PROGRESS'
            or candidate.state != 'AWAITING_NEXT_DECISION'
            or fact.opening is None or candidate.opening is None
            or any(getattr(fact.opening, key) != getattr(candidate.opening, key)
                   for key in ('cycle_id', 'plan_id', 'observation_id', 'started_at'))
            or paper.status != WARN or paper.effective_status(now) != WARN
            or paper.valid_until != fact.opening.deadline or not now < paper.valid_until
            or paper.recovery is None or paper.recovery.phase != 'AWAITING_NEXT_DECISION'
            or paper.recovery.deadline != paper.valid_until
            or broker.status != OK or broker.is_future(now) or broker.as_of is None
            or not now < candidate.opening.deadline
            or run is None or run.state != 'SUPERSEDED'
            or (run.intent.cycle_id, run.intent.plan_id) != (fact.opening.cycle_id, fact.opening.plan_id)
            or run.updated_at != fact.opening.started_at or current.status not in {FAIL, WARN}
            or current.status == WARN and not (current.recovery is not None
                and current.recovery.phase == 'AWAITING_NEXT_DECISION'
                or current.operational_fact is not None and current.operational_fact.kind == 'EXECUTION_HISTORY')
            or any(order.state not in {'FILLED', 'CANCELLED'} for order in run.orders)
            or cycle is None or cycle.operational_fact is None
            or cycle.operational_fact.kind != 'AUTOMATION_CYCLE'
            or cycle.operational_fact.state != 'SUPERSEDED' or cycle.as_of != run.updated_at):
        return rows
    historical = current.operational_fact
    if (historical is not None and historical.kind == 'EXECUTION_HISTORY'
            and any(getattr(historical.opening, key) != getattr(fact.opening, key)
                    for key in ('cycle_id', 'plan_id', 'observation_id', 'started_at'))):
        return rows
    if historical_skip_subject(current,now=now):
        return [replace(row,valid_until=candidate.opening.deadline,recovery=None)
                if row.key == 'broker' else row for row in rows]
    deadline = min(fact.opening.deadline, current.valid_until) if current.valid_until else fact.opening.deadline
    recovery = RecoveryEvidence(phase='AWAITING_NEXT_DECISION', automatic=True, deadline=deadline)
    explanation = (' The plan was safely retired after reconciled cash activity; '
                   'awaiting the next ordinary decision. Original intent and terminal state are retained.')
    replacements = {'broker': replace(broker, valid_until=candidate.opening.deadline, recovery=None),
        'automation_cycle': replace(cycle, value='WAITING FOR NEXT DECISION · PLAN SKIPPED',
            status=WARN, required_current=True,valid_until=deadline, recovery=recovery),
        'trading_run': replace(current, value='SKIPPED · CASH ACTIVITY RECONCILED',
            status=WARN, valid_until=min(current.valid_until, deadline) if current.valid_until else deadline,
            recovery=recovery, detail=current.detail if current.detail.endswith(explanation) else current.detail+explanation)}
    for key in ('automation_step_transport', 'automation_step_reconcile', 'automation_step_complete'):
        row = by_key.get(key)
        resolved = row is not None and resolved_skip_transport(row, current, paper)
        if (row is not None and row.status in {FAIL, WARN} and row.operational_fact is not None
                and row.operational_fact.kind == 'AUTOMATION_CYCLE'
                and row.operational_fact.state == 'SUPERSEDED'
                and (row.as_of == run.updated_at or resolved)):
            value = ('INTERRUPTED · RECONCILED · PLAN SKIPPED' if resolved
                     else 'PLAN SKIPPED · CASH ACTIVITY RECONCILED')
            replacements[key] = replace(row, value=value,
                status=WARN, required_current=True,valid_until=deadline, recovery=recovery)
    return [replacements.get(row.key, row) for row in rows]


@dataclass(frozen=True)
class ActivationFeeWaitDisplay:
    """Display-only clocks earned by the separately owned activation wait."""
    decision_session: date
    observed_at: datetime
    valid_until: datetime
    reason: str = "FEE_POSTING_PENDING"


@dataclass(frozen=True)
class Panel:
    rows: list[Row] = field(default_factory=list)
    now: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    #: Set when a SOURCE failed rather than a check — the panel could not read
    #: the world. Rendered at the top, because every row below it is suspect.
    source_errors: list[str] = field(default_factory=list)
    #: Signed provenance for the financial subset of source_errors. Receipt
    #: replacement changes only its owned scope; GLOBAL is a whole-read failure.
    financial_source_errors: dict[Literal['SHADOW', 'PAPER', 'GLOBAL'], list[str]] = field(default_factory=dict)
    #: Already-earned durable financial evidence for read-only detail sections.
    trial_details: dict = field(default_factory=dict)
    trial_history: list[dict] = field(default_factory=list)
    local_paper_mode: bool = False
    #: Nonfinancial, durable operator review. It never changes row verdicts.
    operator_review: Optional['OperatorReview'] = None
    #: Nonfinancial snapshot delivery. Independent financial row clocks remain
    #: authoritative when another scope needs a fresh operational collection.
    observation_current: bool = True
    observation_changed_scopes: tuple[Literal['SHADOW', 'PAPER'], ...] = ()
    observation_revalidated_keys: tuple[Literal['shadow_verification', 'shadow_nav',
        'shadow_return', 'exposure', 'book', 'terminals', 'paper_reconciliation'], ...] = ()
    observation_valid_until: Optional[datetime] = None
    #: Display-only reuse inside the original maximum observation window.
    #: Neither field can be present in a signed producer snapshot.
    observation_retained: bool = False
    observation_generated_at: Optional[datetime] = None
    #: Signed producer-owned cause witness, separate from financial authority.
    display_basis: dict = field(default_factory=dict)
    #: Consumer-only human delivery; strict observation gates remain separate.
    observation_display_current: Optional[bool] = None
    observation_display_keys: tuple[str, ...] = ()
    close_tick_refresh_until: datetime | None = None
    #: Attached only after an independent, current read of the activation witness.
    activation_fee_wait: ActivationFeeWaitDisplay | None = None

    @property
    def overall(self) -> str:
        """The worst row wins; only optional PENDING rows are omitted.

        A half-built system is full of pending rows; letting them drive the
        headline would leave it permanently amber. A required-current PENDING
        fact is a failed dependency and therefore still participates as red.
        """
        live = [
            r.effective_status(self.now) for r in self.rows
            if r.status != PENDING or r.required_current
        ]
        if self.source_errors:
            live.append(FAIL)
        return max(live, key=lambda s: _STATUS_RANK[s]) if live else PENDING

    @property
    def operational(self) -> str:
        """Current non-trial authority required before verified styling.

        Historical financial evidence remains immutable, but it may not turn a
        screen green while a current required source is stale, unreadable, or
        failing.  PENDING retains its existing meaning: a deliberately absent
        non-runtime capability is not an outage.
        """
        scheduled = self.local_paper_mode and any(
            r.key == 'paper_reconciliation' and r.paper_alignment == 'SCHEDULED'
            and r.valid_until is not None and r.effective_status(self.now) == OK
            for r in self.rows)
        live = [
            (OK if scheduled and r.key in {'automation_cycle', 'automation_step_open'}
                and r.operational_fact is not None
                and r.operational_fact.kind == 'AUTOMATION_CYCLE'
                and r.operational_fact.state == 'WAITING_OPEN' and r.effective_status(self.now) == WARN
                else r.effective_status(self.now)) for r in self.rows
            if (r.key not in OPERATIONAL_INFORMATIONAL_ROW_KEYS
                and not (r.status == WARN and r.has_opening_cutoff(self.now))
                and (r.status != PENDING or r.required_current))
        ]
        if self.source_errors:
            live.append(FAIL)
        return max(live, key=lambda s: _STATUS_RANK[s]) if live else OK

    def row(self, key: str) -> Optional[Row]:
        return next((r for r in self.rows if r.key == key), None)

    @property
    def is_live_trading(self) -> bool:
        environment = self.row('trading_environment')
        return bool(environment and environment.status == OK and environment.value == 'LIVE · real money')


# ── the rows ─────────────────────────────────────────────────────────────────

def trial_verification_row(*, verdict: Optional[str], session: Optional[str],
                           reason_codes=(), verified_at: Optional[datetime] = None,
                           error: Optional[str] = None) -> Row:
    reason_codes = tuple(reason_codes)
    if error:
        return Row("trial_verification", "Trial verification",
                   "TRIAL NOT VERIFIED — EVIDENCE UNREADABLE", UNKNOWN,
                   error, verified_at)
    if verdict != "VERIFIED" or not session:
        reason = str(next(iter(reason_codes), "NO SESSION CERTIFICATE"))
        return Row("trial_verification", "Trial verification",
                   f"TRIAL NOT VERIFIED — {reason.replace('_', ' ')}", FAIL,
                   "performance is informational until every financial clause "
                   "earns one immutable session certificate", verified_at,
                   trial_reason_codes=tuple(reason_codes))
    return Row("trial_verification", "Trial verification",
               f"TRIAL VERIFIED THROUGH {session}", OK,
               "actual broker economics, publication, strategy state, cycle, "
               "book, reconstructed close cash and independent close NAV are "
               "bound by one durable record",
               verified_at)


def trial_metric_row(key: str, label: str, value: Optional[str], *,
                     verified: bool, detail: str,
                     as_of: Optional[datetime]) -> Row:
    if value is None:
        return Row(key, label, "UNAVAILABLE", UNKNOWN, detail, as_of)
    return Row(key, label, value, OK if verified else WARN,
               detail if verified else f"UNVERIFIED · {detail}", as_of)


def shadow_verification_row(
        *, verdict: Optional[str], verification: Optional[str],
        session: Optional[str], sessions_lag: Optional[int] = None,
        error: Optional[str] = None, unreadable: bool = False,
        source_wait: Optional['SourceWait'] = None,
        now: Optional[datetime] = None) -> Row:
    """The broker-free performance authority used by reviewed dual mode."""
    if unreadable:
        return Row(
            "shadow_verification", "Certified shadow strategy",
            "SHADOW NOT VERIFIED — EVIDENCE UNREADABLE", UNKNOWN,
            error or "the certified shadow ledger could not be read")
    if error:
        return Row(
            "shadow_verification", "Certified shadow strategy",
            "SHADOW NOT VERIFIED — VERIFICATION WITHDRAWN", FAIL, error)
    if source_wait is not None:
        # The cached display must escalate at the actual open, including the
        # exact boundary; Row's generic inclusive validity is otherwise kept.
        boundary = source_wait.deadline - timedelta(microseconds=1)
        return Row(
            "shadow_verification", "Certified shadow strategy",
            f"WAITING FOR {source_wait.decision_session} INPUTS",
            WARN if now is not None and now < source_wait.deadline else FAIL,
            f"LAST ATTESTED THROUGH {source_wait.session} · CURRENT SESSION NOT VERIFIED; "
            f"source recovery deadline {source_wait.deadline.isoformat()}",
            as_of=now, required_current=True, valid_until=boundary,
            recovery=RecoveryEvidence(phase='SOURCE_FRONTIER', automatic=True,
                                      deadline=boundary))
    lag = int(sessions_lag or 0)
    if (verdict != "SHADOW_GO" or verification != "VERIFIED"
            or not session or lag != 0):
        reason = (f"{lag} SESSION(S) BEHIND" if lag else
                  "NO CURRENT VERIFIED SESSION")
        return Row(
            "shadow_verification", "Certified shadow strategy",
            f"SHADOW NOT VERIFIED — {reason}", FAIL,
            "strategy performance is authoritative only while the complete "
            "broker-free lineage and current published input history revalidate")
    return Row(
        "shadow_verification", "Certified shadow strategy",
        f"SHADOW VERIFIED THROUGH {session}", OK,
        "sole strategy-performance authority · canonical Wealth Core plus "
        "accepted market inputs · independent of Alpaca PAPER accounting",
        operational_fact=OperationalFact(kind='SHADOW_VERIFICATION', state='VERIFIED', session=session))


def shadow_metric_row(
        key: str, label: str, value: Optional[str], *, verified: bool,
        detail: str, source_wait: Optional['SourceWait'] = None) -> Row:
    if value is None:
        return Row(key, label, "UNAVAILABLE", UNKNOWN, detail)
    if source_wait is not None:
        return Row(key, label, value, WARN,
                   f"LAST ATTESTED THROUGH {source_wait.session} · CURRENT SESSION NOT VERIFIED · {detail}",
                   as_of=source_wait.attested_at)
    return Row(
        key, label, value, OK if verified else WARN,
        detail if verified else f"NOT CURRENT · {detail}")


def paper_reconciliation_row(
        *, state: str, cycle_state: Optional[str] = None,
        detail: str = "", error: Optional[str] = None,
        scheduled_until: Optional[datetime] = None) -> Row:
    """Operational PAPER transport; never a performance authority."""
    if error:
        return Row(
            "paper_reconciliation", "Alpaca PAPER mirror",
            "PAPER NOT VERIFIED · STATUS UNREADABLE", UNKNOWN, error)
    normalized = str(state or "").upper()
    cycle = str(cycle_state or "").upper()
    suffix = f" · cycle {cycle}" if cycle else ""
    if normalized == "CYCLE_FAILED":
        return Row(
            "paper_reconciliation", "Alpaca PAPER mirror",
            "PAPER NOT VERIFIED · LATEST CYCLE FAILED", FAIL,
            (detail or "the latest daily cycle did not complete") + suffix)
    if normalized == "PRIOR_CYCLE_FAILED":
        return Row(
            "paper_reconciliation", "Alpaca PAPER mirror",
            "PAPER NOT VERIFIED · PRIOR CYCLE FAILED · NEXT DECISION PENDING", WARN,
            detail + suffix, paper_alignment='PRIOR_CYCLE_FAILED')
    if normalized == "MISMATCH":
        return Row(
            "paper_reconciliation", "Alpaca PAPER mirror",
            "PAPER NOT VERIFIED · MISMATCH · BLOCKED", FAIL,
            (detail or "a durable PAPER discrepancy blocks future mutations")
            + suffix)
    if normalized == "HISTORICAL_READINESS_UNPROVED":
        return Row(
            "paper_reconciliation", "Alpaca PAPER mirror",
            "PAPER NOT VERIFIED · CURRENT READINESS UNPROVED", FAIL,
            (detail or "current PAPER readiness has no completed proof") + suffix)
    if normalized in {"SCHEDULED", "SCHEDULED_WITH_HISTORY"} and scheduled_until is not None:
        historical = normalized == 'SCHEDULED_WITH_HISTORY'
        return Row(
            "paper_reconciliation", "Alpaca PAPER mirror",
            ("PAPER NOT VERIFIED · SCHEDULED · HISTORICAL MIRROR WARNING" if historical else
             "PAPER NOT VERIFIED · SCHEDULED · POST-CLOSE EVIDENCE PENDING"), WARN if historical else OK,
            detail + suffix, required_current=True,
            valid_until=scheduled_until - timedelta(microseconds=1),
            paper_alignment='SCHEDULED_WITH_HISTORY' if historical else 'SCHEDULED')
    if normalized == "CLEAN":
        return Row(
            "paper_reconciliation", "Alpaca PAPER mirror",
            "PAPER NOT VERIFIED · MIRROR CLEAN", OK,
            (detail or "orders and positions match the informational plan")
            + suffix)
    if normalized == "NOT_STARTED":
        return Row(
            "paper_reconciliation", "Alpaca PAPER mirror",
            "PAPER NOT VERIFIED · NOT STARTED", WARN,
            (detail or "no informational PAPER plan has been transported")
            + suffix)
    return Row(
        "paper_reconciliation", "Alpaca PAPER mirror",
        "PAPER NOT VERIFIED · PENDING", WARN,
        (detail or "ordinary order/fill or post-close unit evidence is pending")
        + suffix, operational_fact=OperationalFact(kind='PAPER_VERIFICATION', state='PENDING'))

def ownership_row(*, state: Optional[str], at: Optional[datetime],
                  error: Optional[str] = None) -> Row:
    """The single most safety-critical fact Sentinel owns.

    The canonical PostgreSQL binding is the only ownership authority. Losing a
    retired JSONL audit file cannot re-arm migration, and ordinary startup has
    no liquidation path. It must still be impossible to look at this panel and
    not know which side of the explicit handover boundary the database records,
    so ownership is row one and is never abbreviated.

    Timeless by design (`freshness=None`): an established handover does not go
    stale. It is true until something supersedes it.  That is an ownership
    fact, not a current-position fact: the account may hold a Sentinel book
    after the historically flat handover.
    """
    if error:
        return Row("ownership", "Ownership", "UNREADABLE", UNKNOWN,
                   f"the canonical binding could not be read — {error}", at)

    # The panel source consumes OwnershipView.state.value directly. These are
    # the canonical database-backed ownership facts; never reinterpret them as
    # stages of the retired handover state machine.
    if state == "OWNED":
        return Row(
            "ownership", "Ownership", "SENTINEL OWNED", OK,
            "canonical PostgreSQL account binding establishes Sentinel "
            "ownership; see Broker for current positions", at)
    if state == "NOT_OWNED":
        return Row(
            "ownership", "Ownership", "NOT ESTABLISHED", WARN,
            "canonical PostgreSQL account binding is absent — Sentinel must "
            "not treat the account as owned", at)
    if state in (None, "UNKNOWN"):
        return Row(
            "ownership", "Ownership", "UNKNOWN", UNKNOWN,
            "canonical ownership state is unknown; no ownership authority is "
            "inferred from audit files", at)

    # Legacy vocabulary is retained only for old direct model callers. The
    # production panel source above never emits these strings; PostgreSQL's
    # OwnershipView enum is authoritative.
    if state in ("SENTINEL_OWNERSHIP_ESTABLISHED",
                 "WEALTH_CORE_BOOTSTRAP_ALLOWED"):
        return Row("ownership", "Ownership", "SENTINEL OWNED", OK,
                   "historical flat handover recorded; see Broker for current "
                   "positions", at)
    # UNINITIALIZED is the state of a store that has never been written, which
    # is where every deployment starts. It is NOT "in progress" — nothing has
    # begun — and saying so would misreport the most important row on the page
    # in the most common condition it will ever be read in.
    if state in (None, "UNKNOWN", "UNINITIALIZED"):
        return Row("ownership", "Ownership", "NOT ESTABLISHED", WARN,
                   "legacy book not yet retired — Wealth Core must not bootstrap",
                   at)
    # Everything between UNINITIALIZED and ESTABLISHED is a real handover that
    # stopped part-way, and that IS worth calling out: a liquidation that
    # submitted and never confirmed flat leaves an account nobody owns cleanly.
    return Row("ownership", "Ownership", state.replace("_", " "), WARN,
               "handover incomplete — it stopped part-way", at)


def exposure_row(*, exposure: Optional[float],
                 controller_active: Optional[bool], adopted: bool = True,
                 session: Optional[str] = None,
                 as_of: Optional[datetime] = None,
                 valid_until: Optional[datetime] = None,
                 recovery: Optional[RecoveryEvidence] = None,
                 error: Optional[str] = None) -> Row:
    """`1.00 PINNED` and `1.00 computed` are different facts and the panel must
    never let them look alike.

    Until items F-H land, the actuator is pinned and nothing varies exposure —
    §6 of the deployment doc stages it that way on purpose. When the controller
    is switched on, this row is where an operator learns that the number is now
    a DECISION. Spelling out PINNED means the change is visible rather than
    inferred from a value that did not move.
    """
    if error or exposure is None or controller_active is None:
        return Row("exposure", "Exposure", "UNKNOWN", UNKNOWN,
                   error or "no durable controller/plan exposure", as_of)
    where = f" · decision {session}" if session else ""
    fact = None
    if session:
        try:
            fact = OperationalFact(kind='CONTROLLER_DECISION',
                state=('ADOPTED' if adopted else 'NOT_ADOPTED') if controller_active else 'PINNED',
                session=session, exposure=Decimal(str(exposure)))
        except ValueError:
            pass  # Invalid evidence cannot earn a normal-work exception.
    if controller_active and adopted:
        return Row("exposure", "Exposure", f"{exposure:.2f}", OK,
                   f"durable current controller plan{where}", as_of,
                   freshness=timedelta(minutes=10), required_current=True,
                   recovery=recovery, valid_until=valid_until, operational_fact=fact)
    if controller_active:
        return Row("exposure", "Exposure", f"{exposure:.2f} NOT ADOPTED", WARN,
                   f"canonical controller decision has no current plan{where}",
                   as_of, freshness=timedelta(minutes=10),
                   required_current=True, recovery=recovery,
                   valid_until=valid_until, operational_fact=fact)
    status = PENDING if adopted else WARN
    detail = ("durable current rollout pins exposure at 1.00"
              if adopted else "pinned rollout has no current plan")
    return Row("exposure", "Exposure", f"{exposure:.2f} PINNED", status,
               detail + where, as_of, freshness=timedelta(minutes=10),
               required_current=True, recovery=recovery,
               valid_until=valid_until, operational_fact=fact)


#: A verdict older than this describes a corpus that has since been through a
#: daily ingest. Shown, never hidden — but labelled, because a stale PASS
#: presented as current is the one way an old verdict does harm.
VERDICT_STALE_AFTER = timedelta(hours=26)


def feed_row(*, frontier: Optional[str], sessions_behind: Optional[int],
             ready: Optional[bool], checks_passed: int, checks_total: int,
             as_of: Optional[datetime], error: Optional[str] = None,
             ingest_running: bool = False,
             checked_at: Optional[datetime] = None,
             ingest_updated_at: Optional[datetime] = None,
             frontier_ahead: bool = False,
             publication_version: Optional[int] = None) -> Row:
    """The data contract, not a row count.

    §8 is explicit that "126 rows" is not the test, so this reports the contract
    VERDICT and how far behind the frontier is. A feed that is complete but four
    sessions stale supports no decision, and a row count would call it healthy.
    """
    if error:
        # A frontier that will not answer WHILE A SEED IS WRITING THAT TABLE is
        # a feed mid-ingest, not an unreadable one. Calling it UNREADABLE was
        # technically true and operationally wrong: the corpus is being built,
        # which the row below already says, and an alarm here would fire for
        # hours every time a seed runs. The ingest row is authoritative during
        # an ingest; this row defers to it.
        if ingest_running:
            return Row("feed", "Feed", "BUILDING", WARN,
                       f"frontier not readable during an ingest — {error}",
                       as_of, required_current=True,
                       recovery=RecoveryEvidence(
                           phase="FEED_INGEST", automatic=True,
                           deadline=(ingest_updated_at + timedelta(minutes=15)
                                     if ingest_updated_at else None)))
        return Row("feed", "Feed", "UNREADABLE", UNKNOWN,
                   f"could not read the feed — {error}", as_of)
    if frontier is None:
        return Row("feed", "Feed", "EMPTY", WARN,
                   "no sessions ingested yet — run feed-seed", as_of,
                   required_current=True)
    if frontier_ahead:
        return Row("feed", "Feed", f"{frontier} · FRONTIER AHEAD", FAIL,
                   "frontier is in the future or is not an exchange session",
                   as_of, required_current=True)
    behind = ("" if sessions_behind is None
              else f" · {sessions_behind} session{'s' if sessions_behind != 1 else ''} behind")
    # THREE states, not two. `ready is None` means the contract check did not
    # COMPLETE — it is the expensive read and it times out against a corpus
    # being bulk-loaded. Reporting that as "contract NOT READY" would raise a
    # red alarm every time someone opened the panel during a seed, which is
    # both wrong and the fastest way to teach an operator to ignore the colour.
    # Same rule as the crash brake's `evaluable`: one flag must not answer both
    # "the evidence says no" and "there is no evidence".
    if sessions_behind is None:
        return Row("feed", "Feed", f"{frontier} · LAG UNKNOWN", UNKNOWN,
                   "exchange-session currency could not be established",
                   as_of, required_current=True)
    if ready is None:
        return Row("feed", "Feed", f"{frontier}{behind}", WARN,
                   "current data verification pending — no matching stored "
                   "verdict is available for this publication; awaiting the "
                   "publisher's measured readiness handoff.", as_of, required_current=True,
                   valid_until=(checked_at + VERDICT_STALE_AFTER
                                if checked_at else None),
                   source_publication_version=publication_version,
                   source_session=frontier,
                   feed_readiness=('AWAITING_VERDICT' if sessions_behind == 0
                       and checks_passed == checks_total == 0 and checked_at is None
                       and type(publication_version) is int and publication_version > 0
                       else None),
                   operational_fact=OperationalFact(kind='MARKET_DATA', state='AWAITING_VERDICT',
                       session=frontier, sessions_behind=sessions_behind))
    verdict = ("contract READY" if ready else "contract NOT READY")

    # WHEN IT WAS MEASURED, always, and an explicit warning once it is old.
    # The page no longer computes the contract — it reads the last stored
    # verdict — so the age is the only thing separating a current answer from
    # one that predates a re-ingest. Undated, a day-old PASS reads as now.
    age = ""
    if checked_at is not None:
        age = f" · checked {checked_at.isoformat()}"

    status = OK if ready else FAIL
    if ready and sessions_behind > 0:
        status = WARN if ingest_running else FAIL
    return Row("feed", "Feed", f"{frontier}{behind}", status,
               f"{verdict} {checks_passed}/{checks_total}{age}", as_of,
               required_current=True,
               recovery=(RecoveryEvidence(
                   phase="FEED_INGEST", automatic=True,
                   deadline=(ingest_updated_at + timedelta(minutes=15)
                             if ingest_updated_at else None))
                         if ingest_running and sessions_behind > 0 else None),
               valid_until=(checked_at + VERDICT_STALE_AFTER
                            if checked_at else None),
               operational_fact=OperationalFact(kind='MARKET_DATA',
                   state='READY' if ready else 'NOT_READY', session=frontier,
                   sessions_behind=sessions_behind))


def ingest_row(*, kind: Optional[str], status: Optional[str],
               chunks_done: int, chunks_total: int, rows_written: int,
               current_chunk: Optional[str], updated_at: Optional[datetime],
               error_message: Optional[str] = None) -> Row:
    """The running (or last) ingest.

    This row exists because of a specific failure: a `feed-seed` launched
    DETACHED died instantly on a missing dependency and was indistinguishable
    from a seed that was running — the recommended way to survive a dropped SSH
    session is also the way to not notice the command failed. A frozen
    `updated_at` is the tell, so the freshness budget here is TIGHT and a stalled
    run goes amber on its own.
    """
    if status is None:
        return Row("ingest", "Ingest", "NONE", PENDING, "no ingest has run", None)
    pct = (100.0 * chunks_done / chunks_total) if chunks_total else 0.0
    where = f" · {current_chunk}" if current_chunk else ""
    detail = f"{rows_written:,} rows{where}"
    if status == "failed":
        return Row("ingest", "Ingest", f"{kind} FAILED", FAIL,
                   error_message or detail, updated_at)
    if status == "running":
        return Row("ingest", "Ingest",
                   f"{kind} {pct:.0f}% · {chunks_done}/{chunks_total}", WARN,
                   detail, updated_at, freshness=timedelta(minutes=15),
                   required_current=True,
                   recovery=RecoveryEvidence(
                       phase="FEED_INGEST", automatic=True,
                       deadline=(updated_at + timedelta(minutes=15)
                                 if updated_at else None)))
    return Row("ingest", "Ingest", f"{kind} complete", OK, detail, updated_at)


def book_row(*, available: Optional[bool], slots_used: Optional[int] = None,
             slots_total: Optional[int] = None, nav: Optional[float] = None,
             cash: Optional[float] = None, blocked: Optional[int] = None,
             unresolved_terminals: Optional[int] = None,
             unpriced_securities: Optional[int] = None,
             pending_actions: Optional[int] = None,
             as_of: Optional[datetime] = None,
             valid_until: Optional[datetime] = None,
             recovery: Optional[RecoveryEvidence] = None,
             error: Optional[str] = None) -> Row:
    """The book, with `blocked` and `unresolved` on the SAME LINE as the NAV.

    Not a layout preference. An unresolved terminal freezes admissions while
    every other number looks fine, and `resolved_equity` goes None while a
    plausible total is still printable. Putting the caveats beside the NAV means
    you cannot read the NAV without reading whether it can be trusted.

    `available=False` means the database was read successfully and no canonical
    state has yet been prepared. An unreadable/malformed state is UNKNOWN, never
    folded into that known absence.
    """
    if error or available is None:
        return Row("book", "Book", "UNKNOWN", UNKNOWN,
                   error or "canonical state could not be read", as_of)
    if not available:
        return Row("book", "Book", "NOT PREPARED", PENDING,
                   "no canonical SessionState has been persisted", as_of)
    if None in (slots_used, slots_total, nav, cash):
        return Row("book", "Book", "UNKNOWN", UNKNOWN,
                   "canonical state lacks book valuation or slot fields", as_of)
    flags = []
    if blocked:
        flags.append("BLOCKED")
    if unresolved_terminals:
        flags.append(f"UNRESOLVED TERMINALS {unresolved_terminals}")
    if unpriced_securities:
        flags.append(f"UNPRICED {unpriced_securities}")
    status = FAIL if flags else OK
    detail = " · ".join(flags) if flags else (
        f"cash ${cash:,.0f} · {pending_actions or 0} pending")
    return Row("book", "Book",
               f"{slots_used}/{slots_total} slots · NAV ${nav:,.0f}",
               status, detail, as_of, freshness=timedelta(minutes=10),
               required_current=True, recovery=recovery,
               valid_until=valid_until)


def terminals_row(*, counters: Optional[dict] = None,
                  current_unresolved: Optional[int] = None,
                  current_pending: Optional[int] = None,
                  as_of: Optional[datetime] = None,
                  valid_until: Optional[datetime] = None,
                  recovery: Optional[RecoveryEvidence] = None,
                  error: Optional[str] = None) -> Row:
    """The settlement counters, which are the honest headline.

    A book that BLOCKS its terminations completes and reports a plausible
    return, so these are the only place that failure is visible. The specific
    reading worth surfacing: `derived_last_mark_settlements == 0` alongside a
    nonzero `unresolved_terminal_events` means the book is blocking rather than
    settling, and every number downstream of it is unevaluable.
    """
    if error:
        return Row("terminals", "Terminals", "UNKNOWN", UNKNOWN, error, as_of)
    if current_unresolved is not None or current_pending is not None:
        if current_unresolved is None or current_pending is None:
            return Row("terminals", "Terminals", "UNKNOWN", UNKNOWN,
                       "canonical terminal state is incomplete", as_of)
        value = (f"unresolved {current_unresolved} · "
                 f"carried {current_pending}")
        if current_unresolved:
            return Row("terminals", "Terminals",
                       f"UNRESOLVED {current_unresolved}", FAIL,
                       value + " · canonical current state", as_of,
                       freshness=timedelta(minutes=10), required_current=True,
                       valid_until=valid_until)
        if current_pending:
            return Row("terminals", "Terminals", value, WARN,
                       "terms are still inside the documented carry window",
                       as_of, freshness=timedelta(minutes=10),
                       required_current=True, recovery=recovery,
                       valid_until=valid_until)
        return Row("terminals", "Terminals", "CLEAR", OK,
                   "no unresolved or carried terminal event in canonical state; "
                   "cumulative settlement mix is not persisted here",
                   as_of, freshness=timedelta(minutes=10),
                   required_current=True, recovery=recovery,
                   valid_until=valid_until)
    if not counters:
        return Row("terminals", "Terminals", "NONE YET", PENDING,
                   "no terminal events resolved on this book", as_of)
    g = lambda k: int(counters.get(k, 0) or 0)                    # noqa: E731
    unresolved, last_mark = g("unresolved_terminal_events"), g(
        "derived_last_mark_settlements")
    parts = (f"exact {g('exact_terminal_settlements')}"
             f" · print {g('market_exit_terminal_settlements')}"
             f" · last-mark {last_mark}"
             f" · zero {g('orphan_zero_writeoffs')}"
             f" · carried {g('pending_terms_carried')}")
    if unresolved and not last_mark:
        return Row("terminals", "Terminals", f"UNRESOLVED {unresolved}", FAIL,
                   "blocking rather than settling — downstream numbers are "
                   "unevaluable · " + parts, as_of)
    if unresolved:
        return Row("terminals", "Terminals", f"unresolved {unresolved}", WARN,
                   parts, as_of)
    return Row("terminals", "Terminals", parts, OK,
               "no unresolved terminal events", as_of)


def broker_row(*, available: Optional[bool], positions: Optional[int] = None,
               agrees: Optional[bool] = None,
               completeness: Optional[str] = None,
               runtime_state: Optional[str] = None,
               working_orders: Optional[int] = None,
               active_commands: Optional[int] = None,
               uncertain_commands: Optional[int] = None,
               command_counts: Optional[Mapping[str, int]] = None,
               command_as_of: Optional[datetime] = None,
               as_of: Optional[datetime] = None,
               recovery: Optional[RecoveryEvidence] = None,
               valid_until: Optional[datetime] = None,
               error: Optional[str] = None) -> Row:
    """Broker state, shown for RECONCILIATION only.

    The dependency direction is `shadow -> Sentinel -> broker`, never the
    reverse, so this row must never read as an input to anything. The rich form
    shows the newest persisted observation and command-journal hazards without
    claiming a reconciliation verdict that was not made durable. The legacy
    `agrees` form remains for pure-model callers that already hold a verdict.
    """
    if error or available is None:
        return Row(
            "broker", "Broker", "RETRYING" if recovery else "UNKNOWN",
            WARN if recovery else UNKNOWN,
            error or "durable broker evidence could not be read", as_of,
            required_current=True, recovery=recovery,
            valid_until=valid_until)
    if not available:
        return Row("broker", "Broker", "NOT SYNCED", PENDING,
                   "no durable broker observation yet", as_of)
    if positions is None:
        return Row("broker", "Broker", "UNKNOWN", UNKNOWN,
                   "broker observation has no position count", as_of)

    # Backward-compatible pure-model surface for callers that already have a
    # reconciliation verdict but not the richer durable observation fields.
    if completeness is None and runtime_state is None:
        if agrees is False:
            return Row("broker", "Broker", f"{positions} positions", FAIL,
                       "DISAGREES with the shadow — the shadow is authoritative",
                       as_of, freshness=timedelta(minutes=10),
                       required_current=True, valid_until=valid_until)
        return Row("broker", "Broker", f"{positions} positions", OK,
                   "agrees with the shadow", as_of,
                   freshness=timedelta(minutes=10), required_current=True,
                   valid_until=valid_until)

    complete = str(completeness or "").upper()
    runtime = str(runtime_state or "").upper()
    working = int(working_orders or 0)
    active = int(active_commands or 0)
    uncertain = int(uncertain_commands or 0)
    if (recovery is not None and recovery.phase == "BROKER_PREFLIGHT_REFRESH"
            and (complete != "COMPLETE" or runtime != "RUNNING"
                 or working or active or uncertain)):
        recovery = None
    value = f"{positions} positions · {working} working"
    journal_age = (f" · latest counted journal update {command_as_of.isoformat()}"
                   if command_as_of else "")
    runtime_label = ("reconciled (RUNNING)" if runtime == "RUNNING"
                     else runtime or "UNKNOWN")
    if command_counts is not None:
        planned = int(command_counts.get('PLANNED', 0))
        inflight = sum(int(count) for state, count in command_counts.items()
                       if state != 'PLANNED')
        journal_detail = (
            f"all-plan journal: {planned} PLANNED (unsent) · {inflight} in-flight · "
            f"{uncertain} uncertain (included in in-flight)")
    else:
        journal_detail = (f"{active} nonterminal command record(s); "
                          "journal scope unavailable (all-plan state counts not supplied)")
    detail = (f"saved observation {complete or 'UNKNOWN'} · saved runtime classification "
              f"{runtime_label} · {journal_detail}{journal_age}")
    if not complete or not runtime:
        return Row("broker", "Broker", value, UNKNOWN,
                   detail, as_of, freshness=timedelta(minutes=10),
                   required_current=True, recovery=recovery,
                   valid_until=valid_until)
    if complete != "COMPLETE":
        return Row("broker", "Broker", value, FAIL,
                   detail, as_of, freshness=timedelta(minutes=10),
                   required_current=True, recovery=recovery,
                   valid_until=valid_until)
    if runtime != "RUNNING" or uncertain:
        if uncertain:
            detail += f" · {uncertain} indeterminate command(s)"
        status = WARN if recovery is not None else FAIL
        return Row("broker", "Broker", value, status,
                   detail, as_of, freshness=timedelta(minutes=10),
                   required_current=True, recovery=recovery,
                   valid_until=valid_until)
    return Row("broker", "Broker", value, OK, detail, as_of,
               freshness=timedelta(minutes=10), required_current=True,
               recovery=recovery, valid_until=valid_until,
               broker_working_orders=working, broker_active_commands=active,
               broker_uncertain_commands=uncertain)


def automation_row(*, installed: Optional[bool] = False,
                   enabled: Optional[bool] = None,
                   killed: Optional[bool] = None,
                   generation: Optional[int] = None,
                   updated_at: Optional[datetime] = None,
                   error: Optional[str] = None) -> Row:
    """Durable automation policy, distinct from supervisor health."""
    if error or installed is None:
        return Row("automation", "Automation", "UNKNOWN", UNKNOWN,
                   error or "automation installation could not be read",
                   updated_at)
    if not installed:
        return Row("automation", "Automation", "NOT INSTALLED", PENDING,
                   "no durable automation control schema exists")
    if enabled is None or killed is None or generation is None:
        return Row("automation", "Automation", "CORRUPT", FAIL,
                   "durable automation control singleton is incomplete",
                   updated_at)
    suffix = f"generation {generation}"
    if not enabled:
        kill = "kill engaged" if killed else "kill released"
        return Row("automation", "Automation", "DISABLED", WARN,
                   f"supervisor-healthy and operationally inert · {kill} · "
                   f"{suffix}", updated_at, operational_fact=OperationalFact(
                       kind='AUTOMATION_POLICY', state='INERT'))
    if killed:
        return Row("automation", "Automation", "ENABLED · KILLED", FAIL,
                   f"operator action required; broker access is blocked · "
                   f"{suffix}", updated_at, operational_fact=OperationalFact(
                       kind='AUTOMATION_POLICY', state='KILLED'))
    return Row("automation", "Automation", "ENABLED · KILL RELEASED", OK,
               f"operational policy permits leader election · {suffix}",
               updated_at, operational_fact=OperationalFact(
                   kind='AUTOMATION_POLICY', state='ENABLED_RELEASED'))


def automation_leader_row(*, installed: Optional[bool],
                          enabled: Optional[bool] = None,
                          killed: Optional[bool] = None,
                          holder: Optional[str] = None,
                          fence: Optional[int] = None,
                          heartbeat_at: Optional[datetime] = None,
                          expires_at: Optional[datetime] = None,
                          active: Optional[bool] = None,
                          parked_heartbeat: Optional[datetime] = None,
                          parked_due: Optional[datetime] = None,
                          recovery_deadline: Optional[datetime] = None,
                          error: Optional[str] = None) -> Row:
    """Current database-fenced leader lease, evaluated by database time."""
    if error or installed is None:
        return Row("automation_leader", "Automation leader", "UNKNOWN",
                   UNKNOWN, error or "leader lease could not be read")
    if not installed:
        return Row("automation_leader", "Automation leader", "NOT INSTALLED",
                   PENDING, "no durable leader lease exists")
    lease = (f"holder {holder or 'none'} · fence "
             f"{fence if fence is not None else 'unknown'} · heartbeat "
             f"{heartbeat_at.isoformat() if heartbeat_at else 'none'} · "
             f"expiry {expires_at.isoformat() if expires_at else 'none'}")
    if enabled is None or killed is None or active is None:
        return Row("automation_leader", "Automation leader", "UNKNOWN",
                   UNKNOWN, lease, heartbeat_at)
    if not enabled or killed:
        return Row("automation_leader", "Automation leader",
                   "INACTIVE BY POLICY", PENDING, lease, heartbeat_at)
    if not active and parked_heartbeat is not None and parked_due is not None:
        from sentinel.automation.parked_wait import progress_expiry
        return Row("automation_leader", "Automation leader", "PARKED", OK,
                   f"scheduler {holder} · next wake {parked_due.isoformat()}",
                   parked_heartbeat, required_current=True,
                   valid_until=progress_expiry(parked_heartbeat, parked_due))
    if not active:
        return Row("automation_leader", "Automation leader", "NO LIVE LEADER",
                   WARN, lease, heartbeat_at, required_current=bool(enabled),
                   recovery=RecoveryEvidence(
                       phase="LEADER_ELECTION", automatic=True,
                       deadline=recovery_deadline))
    return Row("automation_leader", "Automation leader",
               f"{holder} · fence {fence}", OK, lease, heartbeat_at,
               freshness=timedelta(seconds=30), required_current=bool(enabled),
               valid_until=expires_at)


def automation_cycle_row(*, installed: Optional[bool],
                         enabled: Optional[bool] = None,
                         schedule: OpeningSchedule | None = None,
                         discovery_recovery: Optional[RecoveryEvidence] = None,
                         preflight_recovery: Optional[RecoveryEvidence] = None,
                         cycle_id: Optional[str] = None,
                         plan_id: Optional[str] = None,
                         state: Optional[str] = None,
                         decision_session: Optional[str] = None,
                         effective_session: Optional[str] = None,
                         next_wake_at: Optional[datetime] = None,
                         clean_reconciliation_id: Optional[str] = None,
                         failure_code: Optional[str] = None,
                         failure_detail: Optional[str] = None,
                         attempt_count: Optional[int] = None,
                         phase_attempt_count: Optional[int] = None,
                         phase_max_attempts: Optional[int] = None,
                         availability_retry_unbounded: Optional[bool] = None,
                         callback_failure: Optional[str] = None,
                         exception_type: Optional[str] = None,
                         availability_retry_clocks_aware: Optional[bool] = None,
                         observation_callback: Optional[dict] = None,
                         diagnostic: Optional[dict] = None,
                         retry_phase: Optional[str] = None,
                         original_execution_deadline_at: Optional[datetime] = None,
                         first_failure_at: Optional[str] = None,
                         exception_fingerprint: Optional[str] = None,
                         terminal_reason: Optional[str] = None,
                         protected_day_wait: Optional[dict] = None,
                         prepare_at: Optional[datetime] = None,
                         execution_open_at: Optional[datetime] = None,
                         execute_at: Optional[datetime] = None,
                         execution_close_at: Optional[datetime] = None,
                         created_at: Optional[datetime] = None,
                         completed_at: Optional[datetime] = None,
                         updated_at: Optional[datetime] = None,
                         error: Optional[str] = None) -> Row:
    """Latest durable cycle, including its next wake and last clean proof."""
    if error or installed is None:
        return Row("automation_cycle", "Automation cycle", "UNKNOWN", UNKNOWN,
                   error or "automation cycle could not be read", updated_at)
    if not installed:
        return Row("automation_cycle", "Automation cycle", "NOT INSTALLED",
                   PENDING, "no durable automation cycle schema exists")
    if not cycle_id:
        detail = ("this automation generation has no cycle yet; waiting for the next eligible decision · next wake "
                  f"{next_wake_at.isoformat() if next_wake_at else 'none'}")
        if failure_code or failure_detail:
            detail += (f" · failure {failure_code or 'UNCLASSIFIED'}: "
                       f"{failure_detail or 'no detail'}")
        return Row("automation_cycle", "Automation cycle", "WAITING FOR NEXT DECISION",
                   FAIL if failure_code or failure_detail else (
                       WARN if enabled else PENDING), detail,
                   required_current=bool(enabled),
                   recovery=(discovery_recovery
                             if not failure_code and not failure_detail else None),
                   operational_fact=OperationalFact(kind='AUTOMATION_CYCLE', state='DISCOVERY_WAIT'))
    normalized = str(state or "").upper()
    execution_cycle = dict(
        state=state, plan_id=plan_id, failure_code=failure_code,
        diagnostic=diagnostic, clean_reconciliation_id=clean_reconciliation_id,
        terminal_reason=terminal_reason, callback_failure=callback_failure,
        exception_type=exception_type, execution_open_at=execution_open_at,
        execute_at=execute_at, updated_at=updated_at, next_wake_at=next_wake_at,
        execution_close_at=execution_close_at, original_execution_deadline_at=original_execution_deadline_at)
    submitted_progress = submitted_commands_progress(execution_cycle)
    funding_deadline = posting_wait_deadline(execution_cycle)
    detail = (
        f"cycle {cycle_id} · decision {decision_session or 'unknown'} · "
        f"effective {effective_session or 'unknown'} · next wake "
        f"{next_wake_at.isoformat() if next_wake_at else 'none'} · last "
        f"clean reconciliation {clean_reconciliation_id or 'none'}")
    if failure_code or failure_detail:
        detail += (f" · {'progress' if submitted_progress or funding_deadline else 'failure'} {failure_code or 'UNCLASSIFIED'}: "
                   f"{failure_detail or 'no detail'}")
    availability_cycle = dict(
        state=state, retry_phase=retry_phase,
        availability_retry_unbounded=availability_retry_unbounded,
        callback_failure=callback_failure, exception_type=exception_type,
        phase_attempt_count=phase_attempt_count, phase_max_attempts=phase_max_attempts,
        attempt_count=attempt_count, terminal_reason=terminal_reason,
        next_wake_at=next_wake_at, execution_open_at=execution_open_at,
        decision_session=decision_session, effective_session=effective_session,
        failure_code=failure_code, failure_detail=failure_detail,
        protected_day_wait=protected_day_wait, plan_id=plan_id,
        original_execution_deadline_at=original_execution_deadline_at,
        execute_at=execute_at, execution_close_at=execution_close_at,
        prepare_at=prepare_at, updated_at=updated_at, diagnostic=diagnostic,
        observation_callback=observation_callback, clean_reconciliation_id=clean_reconciliation_id)
    if availability_retry_clocks_aware is not None:
        availability_cycle['availability_retry_clocks_aware'] = availability_retry_clocks_aware
    projection = project_cycle_recovery(availability_cycle, allow_legacy_attempt=True)
    recovery = projection.evidence
    wait = projection.protected_wait if normalized == 'RETRY_WAIT' else None
    availability = projection.availability
    if normalized == "RETRY_WAIT":
        status = WARN
        if wait is not None:
            detail += f" · {len(wait.commands)} positively matched protected DAY orders remain working"
        if availability is not None:
            detail += f" · state {normalized} · {callback_failure} · {exception_type}"
        elif projection.availability_refused:
            detail += " · availability retry evidence is malformed or incomplete"
    elif (normalized == "SUPERSEDED"
          and failure_code == "DISCOVERED_AFTER_SESSION_OPEN"):
        status = PENDING
        detail += " · activation waits for the next eligible session; no new order was sent"
    elif funding_deadline is not None:
        status = OK if enabled else PENDING
    elif submitted_progress:
        status = WARN if enabled else PENDING
        recovery = RecoveryEvidence(phase='AUTOMATION_RECONCILING', automatic=True,
                                    next_attempt_at=next_wake_at, deadline=execution_close_at)
    elif failure_code or failure_detail:
        status = FAIL
    elif not normalized:
        status = UNKNOWN
    elif normalized in {"BLOCKED", "MISSED_STATE_ONLY", "SUPERSEDED"}:
        status = FAIL
    elif normalized == "SUCCEEDED":
        status = OK if clean_reconciliation_id else FAIL
        if not clean_reconciliation_id:
            detail += " · invalid success: clean reconciliation is absent"
    else:
        status = WARN if enabled else PENDING
        deadlines = {
            "DISCOVERED": prepare_at,
            "REFRESHING_DATA": execution_open_at,
            "PREPARING": execution_open_at,
            "PLAN_READY": execution_close_at,
            "WAITING_OPEN": execution_close_at,
            "EXECUTING": execution_close_at,
            "RECONCILING": execution_close_at,
        }
        if normalized == "DISCOVERED" and preflight_recovery is not None:
            recovery = preflight_recovery
            detail += " · initial broker reconciliation is running"
        else:
            recovery = RecoveryEvidence(
                phase=f"AUTOMATION_{normalized or 'UNKNOWN'}",
                automatic=True, next_attempt_at=next_wake_at,
                deadline=deadlines.get(normalized))
    if schedule is not None:
        detail += " · " + schedule.deadlines()
    refusal = None
    if (status in {FAIL, WARN} and plan_id and updated_at is not None
            and normalized in {'RECONCILING', 'RETRY_WAIT', 'BLOCKED', 'SUPERSEDED'}
            and failure_code in {'ACTIONABLE_DELTA_REMAINS', 'PURCHASES_REQUIRE_DATABASE_ANCHOR'}):
        refusal = ExecutionRefusal(cycle_id=cycle_id, plan_id=plan_id, code=failure_code,
                                   detail=(failure_detail or '')[:500])
    return Row("automation_cycle", "Automation cycle",
               (availability_label(availability_cycle, availability) if availability is not None
                else "AWAITING CONFIRMED CASH" if funding_deadline is not None
                else normalized or "UNKNOWN"), status, detail, wait.observed_at if wait else updated_at,
               required_current=bool(enabled), recovery=recovery,
               valid_until=(recovery.deadline if recovery is not None
                            and recovery.phase == 'AUTOMATION_CLOSING_DATA' else funding_deadline),
               operational_fact=(OperationalFact(kind='AUTOMATION_CYCLE', state=normalized,
                   session=decision_session if normalized in {'DISCOVERED', 'REFRESHING_DATA', 'PREPARING'} else None,
                   schedule=schedule, execution_refusal=refusal)
                   if normalized in {'DISCOVERED', 'REFRESHING_DATA', 'PREPARING', 'PLAN_READY',
                       'WAITING_OPEN', 'EXECUTING', 'RECONCILING', 'RETRY_WAIT', 'SUCCEEDED',
                       'BLOCKED', 'MISSED_STATE_ONLY', 'SUPERSEDED'} else None))


_AUTOMATION_STEP_DEFINITIONS = (
    ("discovery", "1 · Cycle discovery"),
    ("data", "2 · Data refresh"),
    ("prepare", "3 · Plan preparation"),
    ("open", "4 · Scheduled execution wait"),
    ("transport", "5 · Order transport"),
    ("reconcile", "6 · Broker reconciliation"),
    ("complete", "7 · Cycle completion"),
)
_AUTOMATION_STATE_STEP = {
    "DISCOVERED": 0,
    "REFRESHING_DATA": 1,
    "PREPARING": 2,
    "PLAN_READY": 3,
    "WAITING_OPEN": 3,
    "EXECUTING": 4,
    "RECONCILING": 5,
    "SUCCEEDED": 6,
    "MISSED_STATE_ONLY": 6,
    "SUPERSEDED": 6,
    "BLOCKED": 6,
}
_AUTOMATION_RETRY_STEP = {
    "REFRESH": 1,
    "PREFLIGHT_RECOVER": 1,
    "PREPARE": 2,
    "EXECUTE": 4,
    "RECOVER": 5,
}


def _historical_wake(value):
    try:
        result = datetime.fromisoformat(value) if isinstance(value, str) else value
        return result if isinstance(result, datetime) and result.utcoffset() is not None else None
    except ValueError:
        return None


def automation_step_rows(
        *, installed: Optional[bool], enabled: Optional[bool] = None,
        cycle: Optional[Mapping] = None, events=(),
        discovery_recovery: Optional[RecoveryEvidence] = None,
        error: Optional[str] = None) -> list[Row]:
    """Expand one durable cycle into explicit, non-authoritative progress.

    Later permitted transitions prove earlier gates were passed, even when an
    optional intermediate state was skipped. They never prove a future step.
    """
    if error or installed is None:
        detail = error or "automation step evidence could not be read"
        return [
            Row(f"automation_step_{key}", label, "UNKNOWN", UNKNOWN, detail)
            for key, label in _AUTOMATION_STEP_DEFINITIONS
        ]
    if not installed:
        return [
            Row(f"automation_step_{key}", label, "NOT INSTALLED", PENDING,
                "automation is not installed")
            for key, label in _AUTOMATION_STEP_DEFINITIONS
        ]
    if not enabled:
        return [
            Row(f"automation_step_{key}", label, "MAINTENANCE", PENDING,
                "automation is deliberately disabled")
            for key, label in _AUTOMATION_STEP_DEFINITIONS
        ]
    cycle = dict(cycle or {})
    if not cycle.get("cycle_id"):
        if discovery_recovery is not None:
            return [
                Row(f"automation_step_{key}", label,
                    "WAITING FOR CYCLE" if index == 0 else "NOT REACHED",
                    WARN if index == 0 else PENDING,
                    "current leader is polling; no daily cycle is armed",
                    required_current=index == 0,
                    recovery=discovery_recovery if index == 0 else None,
                    operational_fact=(OperationalFact(kind='AUTOMATION_CYCLE', state='DISCOVERY_WAIT')
                                      if index == 0 else None))
                for index, (key, label) in enumerate(_AUTOMATION_STEP_DEFINITIONS)
            ]
        return [
            Row(
                f"automation_step_{key}", label,
                "MISSING" if index == 0 else "NOT REACHED",
                FAIL if index == 0 else PENDING,
                "enabled automation has no durable current cycle",
                required_current=index == 0)
            for index, (key, label) in enumerate(
                _AUTOMATION_STEP_DEFINITIONS)
        ]

    state = str(cycle.get("state") or "").upper()
    diagnostic = cycle.get("diagnostic")
    diagnostic = dict(diagnostic) if isinstance(diagnostic, Mapping) else {}
    retry_phase = str(
        cycle.get("retry_phase") or diagnostic.get("retry_phase") or ""
    ).upper()
    terminal = state in {"SUCCEEDED", "MISSED_STATE_ONLY", "SUPERSEDED", "BLOCKED"}

    schedule = cycle.get('schedule') or opening_schedule(cycle, events)
    normalized_events = []
    for event in events or ():
        if not isinstance(event, Mapping):
            continue
        normalized_events.append(dict(event))
    observed_indices = []
    step_times: dict[int, datetime] = {}
    interrupted_transport = None
    for event in normalized_events:
        if (str(event.get("from_state") or "").upper() == "EXECUTING"
                and str(event.get("to_state") or "").upper() == "RECONCILING"):
            detail = event.get("detail")
            interrupted_transport = (
                dict(detail) if isinstance(detail, Mapping)
                and (detail.get("failure_code") or detail.get("failure_detail")) else None)
            historical_diagnostic = interrupted_transport.get('diagnostic') if interrupted_transport else None
            if isinstance(historical_diagnostic, Mapping):
                attempt = dict(
                    state='RECONCILING', plan_id=cycle.get('plan_id'),
                    execution_open_at=cycle.get('execution_open_at'), execute_at=cycle.get('execute_at'),
                    execution_close_at=cycle.get('execution_close_at'),
                    original_execution_deadline_at=cycle.get('original_execution_deadline_at'),
                    failure_code=interrupted_transport.get('failure_code'),
                    diagnostic=historical_diagnostic,
                    terminal_reason=historical_diagnostic.get('terminal_reason'),
                    callback_failure=historical_diagnostic.get('callback_failure'),
                    exception_type=historical_diagnostic.get('exception_type'),
                    clean_reconciliation_id=interrupted_transport.get('last_clean_reconciliation_id'),
                    next_wake_at=_historical_wake(interrupted_transport.get('next_wake_at')),
                    updated_at=event.get('at'))
                if submitted_commands_progress(attempt) or posting_wait_deadline(attempt):
                    interrupted_transport = None
        for field in ("from_state", "to_state"):
            event_state = str(event.get(field) or "").upper()
            if event_state in _AUTOMATION_STATE_STEP:
                index = _AUTOMATION_STATE_STEP[event_state]
                observed_indices.append(index)
                at = event.get("at")
                if isinstance(at, datetime):
                    step_times[index] = max(step_times.get(index, at), at)

    state_index = _AUTOMATION_STATE_STEP.get(state)
    if state == "RETRY_WAIT":
        state_index = _AUTOMATION_RETRY_STEP.get(
            retry_phase, max(observed_indices, default=0))
    progress_index = max(
        [index for index in observed_indices if index < 6]
        + ([state_index] if state_index is not None and state_index < 6 else []),
        default=0)

    deadlines = {
        0: cycle.get("prepare_at"),
        1: cycle.get("execution_open_at"),
        2: cycle.get("execution_open_at"),
        3: cycle.get("execution_close_at"),
        4: cycle.get("execution_close_at"),
        5: cycle.get("execution_close_at"),
    }
    projection = project_cycle_recovery(cycle, allow_legacy_attempt=True)
    retry = projection.evidence or projection.protected_recovery
    availability = projection.availability
    wait = projection.protected_wait
    clean_execution_wait = projection.clean_execution_wait
    funding_deadline = posting_wait_deadline(cycle)
    failed_index = None
    if terminal and state != "SUCCEEDED":
        failed_index = _AUTOMATION_RETRY_STEP.get(retry_phase, progress_index)

    rows: list[Row] = []
    for index, (key, label) in enumerate(_AUTOMATION_STEP_DEFINITIONS):
        row_key = f"automation_step_{key}"
        if index in (4, 5) and funding_deadline is not None and not interrupted_transport:
            rows.append(Row(row_key, label, "AWAITING CONFIRMED CASH", OK,
                "The current purchase is still outstanding. The executor will recheck confirmed funds within its original window.",
                cycle.get("updated_at"), required_current=True, valid_until=funding_deadline))
            continue
        if (index == 4 and not terminal and wait is not None
                and not cycle.get("failure_code") and not cycle.get("failure_detail")):
            missed = bool(cycle.get("new_submission_cutoff_expired")
                          and cycle.get("unsent_actionable_deltas"))
            rows.append(Row(
                row_key, label, "MISSED UNSENT BUYs" if missed else "DAY ORDERS WORKING",
                FAIL if missed else WARN,
                ("the original BUY submission cutoff expired with unsent deltas; " if missed else "")
                + f"{len(wait.commands)} positively matched protected DAY orders await settlement; full target completion is unproved",
                wait.observed_at, required_current=True, recovery=retry))
            continue
        if (index == 4 and interrupted_transport
                and (state in {"RECONCILING", "SUPERSEDED", "BLOCKED", "MISSED_STATE_ONLY"}
                     or (state == "RETRY_WAIT" and retry_phase != "EXECUTE")
                     or (state == "SUCCEEDED" and not cycle.get("clean_reconciliation_id")))):
            rows.append(Row(
                row_key, label, "INTERRUPTED · OUTCOME UNVERIFIED", FAIL,
                f"{interrupted_transport.get('failure_code') or 'EXECUTION_INTERRUPTED'}: "
                f"{interrupted_transport.get('failure_detail') or 'broker outcome requires reconciliation'}",
                step_times.get(index) or cycle.get("updated_at"), required_current=True))
            continue
        if index == 6 and terminal:
            success = (
                state == "SUCCEEDED"
                and bool(cycle.get("clean_reconciliation_id")))
            rows.append(Row(
                row_key, label, state, OK if success else FAIL,
                (f"clean reconciliation {cycle.get('clean_reconciliation_id')}"
                 if success else
                 f"{cycle.get('failure_code') or state}: "
                 f"{cycle.get('failure_detail') or ('clean reconciliation is absent'
                    if state == 'SUCCEEDED' else 'operator action required')}"),
                cycle.get("completed_at") or cycle.get("updated_at"),
                required_current=True))
            continue
        if failed_index == index:
            rows.append(Row(
                row_key, label, "FAILED", FAIL,
                f"{cycle.get('failure_code') or state}: "
                f"{cycle.get('failure_detail') or 'operator action required'}",
                cycle.get("updated_at"), required_current=True))
            continue
        if terminal:
            passed = index < progress_index or (
                state == "SUCCEEDED" and index < 6)
        else:
            passed = state_index is not None and index < state_index
        if passed:
            rows.append(Row(
                row_key, label, "COMPLETE", OK,
                f"durable cycle advanced beyond this gate to {state}",
                step_times.get(index) or cycle.get("updated_at")))
            continue
        if not terminal and index == state_index:
            if state == "RETRY_WAIT":
                attempt = retry.attempt if retry.attempt is not None else "?"
                maximum = (retry.maximum_attempts
                           if retry.maximum_attempts is not None else "?")
                value = f"RETRY {attempt}/{maximum}"
                detail = (
                    f"{retry_phase or 'UNKNOWN'} · next "
                    f"{cycle.get('next_wake_at') or 'unknown'}")
                recovery = retry
                if retry.phase == 'WORKING_ORDER_RECONCILIATION':
                    value = 'CHECKING WORKING ORDERS'
                    detail = 'The last clean reconciliation found working orders for this plan.'
                if availability is not None:
                    value = availability_label(cycle, availability)
                    detail += (f" · state {state} · {cycle.get('callback_failure')}"
                               f" · {cycle.get('exception_type')}")
                if clean_execution_wait:
                    value = "READY TO CONTINUE"
                    detail = "clean recovery permits only the original execution window"
            elif state == "DISCOVERED" and cycle.get("preflight_recovery") is not None:
                value = "PREFLIGHT IN PROGRESS"
                detail = "Initial broker reconciliation is running within its original callback deadline."
                recovery = cycle["preflight_recovery"]
            else:
                value = state
                if index in (3, 4, 5):
                    boundaries = (schedule.deadlines() if schedule is not None else
                                  f"new-order cutoff unavailable · lifecycle recovery deadline "
                                  f"(regular-session close) {deadlines.get(index) or 'unknown'}")
                    detail = (
                        f"scheduled execution start {cycle.get('execute_at') or 'unknown'} · "
                        + boundaries)
                else:
                    detail = (
                        f"current automatic step · deadline "
                        f"{deadlines.get(index) or 'unknown'}")
                recovery = RecoveryEvidence(
                    phase=f"AUTOMATION_{key.upper()}", automatic=True,
                    next_attempt_at=cycle.get("next_wake_at"),
                    deadline=deadlines.get(index))
            rows.append(Row(
                row_key, label, value, WARN, detail,
                wait.observed_at if wait is not None else cycle.get("updated_at"), required_current=True,
                recovery=recovery,
                valid_until=(recovery.deadline if recovery is not None
                             and recovery.phase == 'AUTOMATION_CLOSING_DATA' else None)))
            continue
        rows.append(Row(
            row_key, label, "NOT REACHED", PENDING,
            "future step in the current durable cycle; pending completion of "
            + (_AUTOMATION_STEP_DEFINITIONS[index-1][1] if index else 'cycle discovery')))
    if state in {'DISCOVERED', 'REFRESHING_DATA', 'PREPARING', 'PLAN_READY',
                 'WAITING_OPEN', 'EXECUTING', 'RECONCILING', 'RETRY_WAIT', 'SUCCEEDED',
                 'BLOCKED', 'MISSED_STATE_ONLY', 'SUPERSEDED'}:
        rows = [replace(row, operational_fact=OperationalFact(kind='AUTOMATION_CYCLE', state=state,
                    session=cycle.get('decision_session') if state in {'DISCOVERED', 'REFRESHING_DATA', 'PREPARING'} else None,
                    schedule=schedule if row.required_current else None))
                for row in rows]
    return rows


def automation_alerts_row(*, installed: Optional[bool],
                          pending: Optional[int] = None,
                          dead_letter: Optional[int] = None,
                          unacknowledged: Optional[int] = None,
                          retry_attempt: Optional[int] = None,
                          retry_max_attempts: Optional[int] = None,
                          next_attempt_at: Optional[datetime] = None,
                          as_of: Optional[datetime] = None,
                          incidents: Optional[list[str]] = None,
                          error: Optional[str] = None) -> Row:
    """Durable outbox pressure; missing data never renders as zero."""
    if error or installed is None:
        return Row("automation_alerts", "Automation alerts", "UNKNOWN",
                   UNKNOWN, error or "alert outbox could not be read", as_of)
    if not installed:
        return Row("automation_alerts", "Automation alerts", "NOT INSTALLED",
                   PENDING, "no durable alert outbox exists")
    if pending is None or dead_letter is None or unacknowledged is None:
        return Row("automation_alerts", "Automation alerts", "UNKNOWN",
                   UNKNOWN, "alert counts are incomplete", as_of)
    value = (f"{pending} pending · {dead_letter} DLQ · "
             f"{unacknowledged} unacked")
    status = FAIL if dead_letter else WARN if unacknowledged or pending else OK
    return Row("automation_alerts", "Automation alerts", value, status,
               " | ".join(incidents or [
                   f"Durable notification history: {pending} pending delivery, "
                   f"{dead_letter} failed delivery, {unacknowledged} critical alerts awaiting acknowledgement"]), as_of,
               required_current=bool(dead_letter),
               recovery=(RecoveryEvidence(
                   phase="ALERT_DELIVERY", automatic=True,
                   attempt=retry_attempt,
                   maximum_attempts=retry_max_attempts,
                   next_attempt_at=next_attempt_at)
                         if pending and not dead_letter and not unacknowledged
                         else None))


def alert_dispatcher_row(*, installed: Optional[bool],
                         dispatchers: Optional[list[dict]] = None,
                         push_required: bool = False,
                         active_subscriptions: Optional[int] = None,
                         retired_subscriptions: Optional[int] = None,
                         last_push_success_at: Optional[datetime] = None,
                         last_push_failure_at: Optional[datetime] = None,
                         retry_attempt: Optional[int] = None,
                         retry_max_attempts: Optional[int] = None,
                         next_attempt_at: Optional[datetime] = None,
                         maximum_age_seconds: float = 30,
                         error: Optional[str] = None) -> Row:
    """Durable alert-dispatcher and first-party delivery health."""
    if error or installed is None:
        return Row("alert_dispatcher", "Alert delivery", "UNKNOWN", UNKNOWN,
                   error or "alert dispatcher health could not be read",
                   required_current=push_required or installed is True)
    if not installed:
        return Row("alert_dispatcher", "Alert delivery", "NOT INSTALLED",
                   FAIL if push_required else PENDING,
                   "no durable alert-dispatcher health schema exists",
                   required_current=push_required)
    if not dispatchers:
        return Row("alert_dispatcher", "Alert delivery", "NO DISPATCHER",
                   FAIL, "health schema exists but no dispatcher has registered",
                   required_current=True)

    failed = []
    degraded = []
    for item in dispatchers:
        identity = str(item.get("dispatcher_id") or "unknown")
        state = str(item.get("state") or "UNKNOWN").upper()
        age = item.get("heartbeat_age_seconds")
        if (not isinstance(age, (int, float)) or age < 0
                or age > maximum_age_seconds or state == "FAILED"
                or state not in {"STARTING", "HEALTHY", "DEGRADED"}):
            failed.append(identity)
        elif state != "HEALTHY":
            degraded.append(identity)
    healthy = len(dispatchers) - len(failed) - len(degraded)
    value = (f"{healthy} healthy · {len(degraded)} degraded · "
             f"{len(failed)} failed")
    missing_push = push_required and active_subscriptions == 0
    unknown_push = push_required and active_subscriptions is None
    status = FAIL if failed or missing_push or unknown_push else (
        WARN if degraded else OK)
    detail_parts = []
    for item in dispatchers:
        detail_parts.append(
            f"{item.get('dispatcher_id') or 'unknown'} "
            f"{item.get('state') or 'UNKNOWN'} · heartbeat "
            f"{item.get('heartbeat_age_seconds')}s · failures "
            f"{item.get('consecutive_failures')} · last success "
            f"{item.get('last_success_at') or 'none'} · "
            f"{item.get('last_error') or 'no error'}")
    if push_required:
        detail_parts.append(
            "Web Push subscriptions "
            f"{active_subscriptions if active_subscriptions is not None else 'UNKNOWN'} active"
            f" · {retired_subscriptions if retired_subscriptions is not None else 'UNKNOWN'} retired"
            f" · last success {last_push_success_at or 'none'}"
            f" · last failure {last_push_failure_at or 'none'}")
    as_of = max(
        (item.get("heartbeat_at") for item in dispatchers
         if item.get("heartbeat_at") is not None), default=None)
    return Row("alert_dispatcher", "Alert delivery", value, status,
               " | ".join(detail_parts), as_of, required_current=True,
                   recovery=(RecoveryEvidence(
                   phase="ALERT_TRANSPORT", automatic=True,
                   attempt=retry_attempt,
                   maximum_attempts=retry_max_attempts,
                   next_attempt_at=next_attempt_at)
                         if degraded and not failed and not missing_push
                         and not unknown_push else None))


MARKET_BUY_OBSERVATION = "MARKET_BUY_OBSERVATION"
MARKET_SALE_OBSERVATION = "MARKET_SALE_OBSERVATION"


def alpaca_account_row(
        *, available: Optional[bool], broker: Optional[str] = None,
        account_id: Optional[str] = None,
        expected_account_id: Optional[str] = None,
        expected_broker: str = "alpaca",
        status: Optional[str] = None, flags: Optional[dict] = None,
        equity=None, cash=None, buying_power=None, multiplier=None,
        observed_at: Optional[datetime] = None,
        valid_until: Optional[datetime] = None,
        recovery: Optional[RecoveryEvidence] = None,
        matched_protected_reservation: Optional[dict] = None,
        matched_operator_reservation: Optional[str] = None,
        operator_reservation_terms: str = "LIMIT/DAY",
        market_working: Optional[RecoveryEvidence] = None,
        error: Optional[str] = None) -> Row:
    """Latest account result already admitted through the execution membrane."""
    if error or available is None:
        return Row(
            "alpaca_account", "Alpaca Account",
            "RETRYING" if recovery else "UNKNOWN",
            WARN if recovery else UNKNOWN,
            error or "durable account evidence could not be read", observed_at,
            required_current=True, recovery=recovery,
            valid_until=valid_until)
    if not available:
        return Row(
            "alpaca_account", "Alpaca Account", "NO DURABLE SNAPSHOT", FAIL,
            "run the guarded account-snapshot path; the panel never polls Alpaca",
            observed_at, required_current=True)
    normalized_broker = str(broker or "").lower()
    normalized_status = str(status or "").upper()
    if (normalized_broker != expected_broker or not account_id
            or not expected_account_id):
        return Row(
            "alpaca_account", "Alpaca Account", "IDENTITY UNKNOWN", UNKNOWN,
            "broker, observed account, and bound account are all required",
            observed_at, required_current=True)
    if account_id != expected_account_id:
        return Row(
            "alpaca_account", "Alpaca Account", "IDENTITY MISMATCH", FAIL,
            f"observed {account_id} · bound {expected_account_id}", observed_at,
            required_current=True)
    if any(value is None for value in (
            equity, cash, buying_power, multiplier)):
        return Row(
            "alpaca_account", "Alpaca Account", "ECONOMICS INCOMPLETE", UNKNOWN,
            f"account {account_id} lacks equity/cash/buying-power/multiplier",
            observed_at, required_current=True)
    try:
        equity_value = Decimal(str(equity))
        cash_value = Decimal(str(cash))
        buying_power_value = Decimal(str(buying_power))
        multiplier_value = Decimal(str(multiplier))
    except (InvalidOperation, TypeError, ValueError) as exc:
        return Row(
            "alpaca_account", "Alpaca Account", "ECONOMICS INVALID", FAIL,
            f"account {account_id} has non-decimal economics", observed_at,
            required_current=True)
    flags = dict(flags or {})
    blocking = sorted(
        key for key in (
            "trading_blocked", "account_blocked", "trade_suspended_by_user")
        if flags.get(key) is True)
    economics_failures = []
    reservation = None
    matched_hold = False
    operator_hold = None
    market_wait = False
    if not all(value.is_finite() for value in (
            equity_value, cash_value, buying_power_value, multiplier_value)):
        economics_failures.append("non-finite economics")
    else:
        if equity_value <= 0:
            economics_failures.append("nonpositive equity")
        if cash_value < 0:
            economics_failures.append("negative cash")
        if buying_power_value < 0:
            economics_failures.append("negative buying power")
        if multiplier_value != Decimal(1):
            economics_failures.append("multiplier is not cash-only 1")
        reservation = _protected_day_wait(matched_protected_reservation)
        matched_hold = bool(
            reservation is not None and observed_at is not None
            and reservation.deployment[2] == account_id
            and abs((reservation.observed_at - observed_at).total_seconds()) <= 600
            and buying_power_value <= cash_value
            and abs((cash_value - buying_power_value) - reservation.reserved_cash) <= Decimal("1.00"))
        if matched_operator_reservation is not None:
            try:
                amount = Decimal(matched_operator_reservation)
                if (amount.is_finite() and amount > 0 and 0 <= buying_power_value < cash_value
                        and abs(cash_value-buying_power_value-amount) <= Decimal("1.00")):
                    operator_hold = amount
            except (InvalidOperation, TypeError, ValueError):
                pass
        market_wait = (market_working is not None
            and market_working.phase == MARKET_BUY_OBSERVATION
            and market_working.automatic and not market_working.operator_required
            and observed_at is not None and market_working.deadline is not None
            and market_working.deadline > observed_at
            and 0 <= buying_power_value <= cash_value
            and not matched_hold and operator_hold is None)
        if (abs(buying_power_value - cash_value) > Decimal("1.00")
                and not matched_hold and operator_hold is None and not market_wait):
            economics_failures.append(
                "buying power differs from cash by more than $1")
        if matched_hold:
            reservation_until = min(reservation.deadline, reservation.observed_at + timedelta(minutes=10))
            valid_until = min(valid_until, reservation_until) if valid_until else reservation_until
    state_ok = (
        normalized_status == "ACTIVE" and not blocking
        and not economics_failures)
    market_wait = state_ok and market_wait
    if market_wait:
        deadline = market_working.deadline
        valid_until = min(valid_until, deadline) if valid_until else deadline
    value = f"{normalized_status or 'UNKNOWN'} · {account_id}"
    detail = (
        f"equity ${equity_value:,.2f} · cash ${cash_value:,.2f} · "
        f"buying power ${buying_power_value:,.2f} · multiplier {multiplier_value}"
        + (f" · FLAGS {', '.join(blocking)}" if blocking else
           " · no blocking flags")
        + (f" · CONTRACT {', '.join(economics_failures)}" if economics_failures
           else " · broker buying power recorded with a working MARKET/DAY buy"
           if market_wait else " · cash-only contract valid")
        + (f" · ${reservation.reserved_cash:,.2f} reserved by {len(reservation.commands)} positively matched protected DAY orders"
           if all(value.is_finite() for value in (cash_value, buying_power_value)) and matched_hold else "")
        + (f" · ${operator_hold:,.2f} reserved by freshly matched native {operator_reservation_terms} buys (operator evidence only)"
           if operator_hold is not None else ""))
    return Row(
        "alpaca_account", "Alpaca Account", value,
        WARN if market_wait else OK if state_ok else FAIL, detail, observed_at,
        freshness=timedelta(minutes=10), required_current=True,
        recovery=market_working if market_wait else recovery, valid_until=valid_until,
        operational_fact=(OperationalFact(kind='ALPACA_ACCOUNT', state='READY_SNAPSHOT')
                          if state_ok and not (market_wait or matched_hold or operator_hold is not None)
                          else None))


def backup_restore_row(
        *, base_at: Optional[datetime], restore_at: Optional[datetime],
        runtime_at: Optional[datetime] = None,
        base_proof: Optional[dict] = None,
        restore_proof: Optional[dict] = None,
        runtime_proof: Optional[dict] = None,
        maintenance_proof: Optional[dict] = None,
        maintenance_at: Optional[datetime] = None,
        now: datetime, recovery: Optional[RecoveryEvidence] = None,
        runtime_valid_until: Optional[datetime] = None,
        error: Optional[str] = None) -> Row:
    """Daily base-backup and monthly restore-drill evidence."""
    stamps = [stamp for stamp in (base_at, restore_at, runtime_at) if stamp]
    as_of = max(stamps) if stamps else None
    if error:
        return Row("backup_restore", "Backup / Restore", "UNKNOWN", UNKNOWN,
                   error, as_of, required_current=True)
    missing = []
    if base_at is None:
        missing.append("base backup")
    if restore_at is None:
        missing.append("restore drill")
    if runtime_at is None:
        missing.append("runtime restore chain")
    base_age = now - base_at if base_at else None
    restore_age = now - restore_at if restore_at else None
    lag_failures = []
    hard_failures = []
    if base_age is not None and base_age > timedelta(hours=26):
        lag_failures.append("base backup exceeds 26h objective")
    if restore_age is not None and restore_age > timedelta(days=31):
        hard_failures.append("restore drill exceeds 31d objective")
    if runtime_valid_until is None or now > runtime_valid_until:
        lag_failures.append("runtime restore-chain proof is past its cadence")
    base_proof = dict(base_proof or {})
    restore_proof = dict(restore_proof or {})
    runtime_proof = dict(runtime_proof or {})
    base_name_value = str(base_proof.get("base_backup") or "")
    system_id = str((base_proof if base_at else runtime_proof).get("system_identifier") or "")
    if base_at and not all(base_proof.get(key) for key in (
            "base_backup", "marker", "marker_lsn", "marker_wal",
            "system_identifier")):
        hard_failures.append("complete base/WAL proof is malformed")
    try:
        wal_segments = int(runtime_proof.get("wal_segments") or 0)
    except (TypeError, ValueError):
        wal_segments = 0
    if (runtime_proof.get("enabled") is not True
            or runtime_proof.get("wal_integrity") != "sha256-sidecar-v1"
            or not runtime_proof.get("recoverable_from_wal")
            or not runtime_proof.get("recoverable_through_wal")
            or wal_segments < 1):
        hard_failures.append("runtime restore-chain authority is invalid")
    if base_at and (str(runtime_proof.get("base_backup") or "") != base_name_value
                    or str(runtime_proof.get("system_identifier") or "") != system_id):
        hard_failures.append("runtime chain disagrees with base backup")
    # A monthly semantic drill normally names an older daily base generation.
    # It remains valid through its 31-day objective as long as it proves the
    # same database system identity; requiring it to name today's base would
    # make every successful daily backup falsely turn the panel red.
    if restore_at and (restore_proof.get("physical_only") is not False
            or not restore_proof.get("base_backup")
            or str(restore_proof.get("system_identifier") or "") != system_id
            or not restore_proof.get("marker")
            or not restore_proof.get("target_lsn")):
        hard_failures.append("full semantic restore proof is invalid")
    if missing:
        reports = ((base_at, base_proof), (restore_at, restore_proof), (runtime_at, runtime_proof))
        coherent = all(not proof if stamp is None else stamp <= now for stamp, proof in reports)
        # The writer's verified WAL chain names the selected base even when
        # separate operator backup and drill reports have not arrived yet.
        current_chain = (runtime_at is not None and system_id and runtime_proof.get('base_backup')
                         and not lag_failures and not hard_failures)
        report_only = coherent and not any((maintenance_proof, recovery)) and (len(missing) == 3 or current_chain)
        deadlines = []
        if report_only and current_chain:
            deadlines.append(runtime_valid_until)
            if base_at:
                deadlines.append(base_at + timedelta(hours=26))
            if restore_at:
                deadlines.append(restore_at + timedelta(days=31))
        return Row(
            "backup_restore", "Backup / Restore", "MISSING EVIDENCE", FAIL,
            "missing " + " and ".join(missing), as_of, required_current=True,
            valid_until=min(deadlines) if deadlines else None,
            operational_fact=OperationalFact(kind='BACKUP_REPORT', state='NOT_REPORTED') if report_only else None)
    assert base_age is not None and restore_age is not None
    base_name = base_name_value or "invalid"
    value = (
        f"BASE {base_age.total_seconds() / 3600:.1f}h · "
        f"RESTORE {restore_age.total_seconds() / 86400:.1f}d")
    runtime = (
        f" · runtime chain {runtime_at.isoformat()}" if runtime_at else
        " · no later runtime-chain proof")
    detail = f"{base_name}{runtime}"
    failures = [*hard_failures, *lag_failures]
    if failures:
        detail += " · " + " · ".join(failures)
    recoverable = bool(lag_failures and not hard_failures and recovery is not None)
    # Only the exact predecessor -> successor transition is an ordinary wait.
    # A generic recent backup or phase label cannot excuse an integrity failure.
    if maintenance_proof is not None:
        try:
            progress = BackupMaintenanceProgress.model_validate(maintenance_proof)
            start = datetime.fromtimestamp(progress.started_at, timezone.utc)
            end = datetime.fromtimestamp(progress.deadline, timezone.utc)
            identity_matches = (
                progress.system_identifier == system_id
                and str(runtime_proof.get('system_identifier') or '') == system_id
                and progress.base_backup == base_name_value
                and progress.predecessor_base == str(runtime_proof.get('base_backup') or '')
                and maintenance_at is not None and start <= maintenance_at <= now
                and base_at <= maintenance_at and restore_at <= now
                and 0 < progress.deadline-progress.started_at <= 3600
                and start-timedelta(minutes=10) <= runtime_at <= now)
            transition = hard_failures == ['runtime chain disagrees with base backup']
            ordinary_lag = not hard_failures and lag_failures == ['runtime restore-chain proof is past its cadence']
            copying_predecessor = (progress.phase == 'BASE_BACKUP'
                and progress.base_backup == progress.predecessor_base
                and not hard_failures and (not lag_failures or ordinary_lag))
            verifying_successor = (progress.phase in {'VERIFY_RESTORE', 'VERIFY_CHAIN'}
                and (transition or ordinary_lag))
            if (identity_matches and start <= now < end
                    and all(lag == 'runtime restore-chain proof is past its cadence' for lag in lag_failures)
                    and (copying_predecessor or verifying_successor)):
                boundary = min(end, base_at+timedelta(hours=26), restore_at+timedelta(days=31))
                return Row('backup_restore', 'Backup / Restore', 'BACKUP CHECK IN PROGRESS', WARN,
                    detail + f' · maintenance {progress.phase}; deadline {end.isoformat()}',
                    maintenance_at, required_current=True, valid_until=boundary,
                    recovery=RecoveryEvidence(phase='BACKUP_MAINTENANCE', automatic=True, deadline=boundary))
            if identity_matches and progress.phase == 'FAILED' and maintenance_at >= runtime_at:
                failures.append('the latest backup maintenance attempt failed')
                detail += ' · the latest backup maintenance attempt failed'
                recoverable = False
        except (ValueError, TypeError, OverflowError):
            # Malformed progress is never permission to mask a real failure.
            pass
    chain_current = (not failures or failures == ['base backup exceeds 26h objective'])
    if chain_current and all(stamp <= now for stamp in stamps):
        chain_deadline = min(restore_at+timedelta(days=31), runtime_valid_until)
        return Row('backup_restore', 'Backup / Restore', value,
            WARN if failures else OK, detail, as_of, required_current=True,
            valid_until=chain_deadline,
            operational_fact=OperationalFact(kind='BACKUP_REPORT', state='CHAIN_CURRENT',
                backup_objective_at=base_at+timedelta(hours=26)))
    return Row(
        "backup_restore", "Backup / Restore", value,
        WARN if recoverable else (FAIL if failures else OK), detail, as_of,
        valid_until=min(bound for bound in (base_at+timedelta(hours=26),
            restore_at+timedelta(days=31), runtime_valid_until) if bound is not None),
        required_current=True, recovery=(recovery if recoverable else None))


def runtime_identity_row(
        *, runtime_git: Optional[str], runtime_image: Optional[str],
        reviewed_git: Optional[str], reviewed_image: Optional[str],
        certificate_sha256: Optional[str], lifecycle_current: Optional[bool],
        authority_verdict: Optional[str], checked_at: Optional[datetime],
        valid_until: Optional[datetime] = None,
        live: bool = False,
        error: Optional[str] = None) -> Row:
    """Compare runtime observations with signed reviewed artifact claims."""
    if error:
        return Row("runtime_identity", "Runtime Identity", "UNKNOWN", UNKNOWN,
                   error, checked_at, required_current=True)
    missing = [name for name, value in (
        ("runtime Git", runtime_git), ("runtime image", runtime_image),
        ("reviewed Git", reviewed_git), ("reviewed image", reviewed_image),
        ("certificate", certificate_sha256), ("authority verdict", authority_verdict),
        ("checked at", checked_at),
    ) if not value and (name != 'reviewed Git' or not live)]
    if missing:
        return Row(
            "runtime_identity", "Runtime Identity", "INCOMPLETE", FAIL,
            "missing " + ", ".join(missing), checked_at,
            required_current=True)
    matches = (
        lifecycle_current is True
        and str(authority_verdict).upper() == "PASS"
        and (live or runtime_git == reviewed_git)
        and runtime_image == reviewed_image)
    value = (
        f"GIT {str(runtime_git)[:12]} · IMAGE {str(runtime_image)[:19]}")
    reviewed_source = 'LIVE runtime verification' if live else f'reviewed Git {reviewed_git}'
    detail = (
        f"{reviewed_source} · reviewed image {reviewed_image} · "
        f"certificate {str(certificate_sha256)[:12]} · "
        f"lifecycle {'current' if lifecycle_current else 'invalid'} · "
        f"authority {str(authority_verdict).upper()}")
    return Row(
        "runtime_identity", "Runtime Identity", value,
        OK if matches else FAIL, detail, checked_at,
        freshness=timedelta(minutes=5), required_current=True,
        valid_until=valid_until)


def execution_authority_row(
        *, installed: Optional[bool] = False,
        runtime_verdict: Optional[str] = None,
        runtime_detail: Optional[str] = None,
        checked_at: Optional[datetime] = None,
        lifecycle_status: Optional[str] = None,
        certificate_sha256: Optional[str] = None,
        expires_at: Optional[datetime] = None,
        authority_mode: Optional[str] = None,
        historical_causality: Optional[str] = None,
        maximum_exposure: Optional[str] = None,
        authority_generation: Optional[int] = None,
        lifecycle_current: Optional[bool] = None,
        verdict_binding_matches: Optional[bool] = None,
        reviewed_git_commit: Optional[str] = None,
        reviewed_image_digest: Optional[str] = None,
        owner_local_runtime: bool = False,
        runtime_git_commit: Optional[str] = None,
        runtime_image_digest: Optional[str] = None,
        error: Optional[str] = None) -> Row:
    """Durable runtime verdict plus clearly non-authoritative lifecycle facts.

    Certificate presence, lifecycle state and expiry are useful facts, but are
    not a signature/environment/account verification.  Only a verdict already
    persisted by the automation authority checker may render as valid here.
    """
    live = authority_mode == 'LIVE'
    label = 'Live execution authority' if live else 'Paper execution authority'
    if error or installed is None:
        return Row("authority", label, "UNKNOWN",
                   UNKNOWN, error or "execution authority could not be read",
                   checked_at)
    lifecycle = (
        f"lifecycle-only: {lifecycle_status or 'no active certificate'}"
        f" · certificate "
        f"{certificate_sha256[:12] if certificate_sha256 else 'none'}"
        f" · expires {expires_at.isoformat() if expires_at else 'unknown'}"
        f" · mode {authority_mode or 'unknown'}"
        f" · historical causality {historical_causality or 'unknown'}"
        f" · maximum exposure {maximum_exposure or 'not separately bounded'}"
        f" · authority generation "
        f"{authority_generation if authority_generation is not None else 'none'}")
    if not installed:
        return Row("authority", label, "NOT INSTALLED",
                   FAIL, "no durable certificate authority schema exists")
    lifecycle_failure = None
    if lifecycle_status != "ACTIVE":
        lifecycle_failure = (
            "durable certificate lifecycle is "
            f"{lifecycle_status or 'missing'}")
    elif not certificate_sha256:
        lifecycle_failure = "durable active certificate identity is missing"
    elif lifecycle_current is not True:
        lifecycle_failure = (
            "durable active certificate is not proven current and unrevoked")

    if lifecycle_failure is not None:
        verdict = str(runtime_verdict or "NO CURRENT AUTHORITY").upper()
        return Row("authority", label,
                   f"{verdict} · LIFECYCLE INVALID", FAIL,
                   f"{lifecycle_failure}; persisted runtime verdict cannot "
                   f"override it; {lifecycle}", checked_at)
    if not runtime_verdict:
        return Row("authority", label, "UNKNOWN",
                   UNKNOWN,
                   "no durable runtime authority verdict; " + lifecycle)
    verdict = str(runtime_verdict).upper()
    if verdict in {"VALID", "AUTHORIZED", "PASS"}:
        if verdict_binding_matches is not True:
            return Row(
                "authority", label,
                f"{verdict} · VERDICT BINDING INVALID", FAIL,
                "persisted runtime verdict is not bound to the currently "
                f"active certificate; {lifecycle}", checked_at)
        status = OK
    elif verdict in {"UNKNOWN", "NOT_CHECKED", "UNCHECKED"}:
        status = UNKNOWN
    else:
        status = FAIL
    reference_label = 'certificate original reviewed' if owner_local_runtime else 'reviewed'
    detail = (f"persisted runtime verdict: {runtime_detail or 'no detail'}; "
              f"{lifecycle}; {reference_label} Git "
              f"{reviewed_git_commit or 'missing'} · {reference_label} image "
              f"{reviewed_image_digest or 'missing'}")
    if owner_local_runtime:
        detail += (f" · current owner-authorized LOCAL PAPER runtime Git {runtime_git_commit or 'unavailable'}"
                   f" · image {runtime_image_digest or 'unavailable'}; "
                   "the certificate's original reviewed references do not certify this local image")
    digest = f" · {certificate_sha256[:12]}" if certificate_sha256 else ""
    return Row("authority", label,
               f"{verdict}{digest}", status, detail, checked_at,
               freshness=AUTHORITY_VERDICT_FRESHNESS, required_current=True,
               valid_until=expires_at if live else None)


__all__ = ["FAIL", "FINANCIAL_AUTHORITY_ROW_KEYS",
           "OPERATIONAL_INFORMATIONAL_ROW_KEYS", "NO_PERFORMANCE_HERE",
           "OK", "PENDING", "Panel", "Row", "OperationalFact", "SHADOW_ROW_KEYS",
           "TRIAL_ROW_KEYS", "UNKNOWN", "WARN", "automation_alerts_row",
           "alert_dispatcher_row",
           "automation_cycle_row", "automation_leader_row", "automation_row",
           "automation_step_rows",
           "alpaca_account_row", "backup_restore_row", "book_row", "broker_row",
           "execution_authority_row", "exposure_row", "feed_row", "ingest_row",
           "ownership_row", "paper_reconciliation_row", "runtime_identity_row",
           "shadow_metric_row", "shadow_verification_row", "terminals_row"]
