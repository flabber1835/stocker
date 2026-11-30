"""Paper-specific readiness, authority, plan, and grant validation."""

from __future__ import annotations

from sentinel.execution import feed_inputs

import hashlib

import json

from datetime import date, datetime, timedelta

from decimal import Decimal, InvalidOperation

from typing import Mapping, Optional

from zoneinfo import ZoneInfo

from sentinel import (
    backup_runtime_authority,
    binding as binding_mod,
    dual_plan_authority,
    identity as system_identity,
    informational_paper_mirror,
    schema,
    trial,
    trial_close,
    trial_fills,
)

from sentinel.authority import (
    AuthorityRefused,
    PAPER_OBSERVATION_ONLY,
    RolloutMode,
    load_rollout_state,
    require_observation_safety_authority,
)

from sentinel.controller.concordance import is_concordance_identity
from sentinel.controller.median5 import enabled as is_median5

from sentinel.core import catchup

from sentinel.core.decision import (
    DEFENSIVE_SECURITY_ID,
    build_execution_plan,
    publication_fingerprint,
    runtime_strategy_identity,
    shadow_target,
)

from sentinel.core.production import (
    CONCORDANCE_WITNESS_PROSPECTIVE,
    SessionState,
    advance_and_persist,
    load_published_session,
    warm_session_state,
)

from sentinel.execution import broker_cash, executor, journal

from sentinel.execution.authority_gate import (
    build_fresh_execution_guard,
    require_current_authority,
)

from sentinel.execution.contract import (
    BrokerAccountIdentity,
    BrokerAccountSnapshot,
    BrokerInstrument,
    BrokerObservation,
    ExecutionBroker,
    MalformedBrokerEvidence,
)

from sentinel.execution.guarded import (
    AutomationExecutionGrant,
    BrokerAuthorityRefused,
    BrokerOperation,
    GuardedExecutionBroker,
    ManualExecutionGrant,
    PaperPreparationGrant,
)

from sentinel.execution.plan import ExecutionPlan

from sentinel.feed import calendar, publication, readiness, store as feed_store

from .model import (
    PaperActivationRefused,
    PaperRetryableRefused,
)

def _require_mutation_backup(conn, *, operation: str, activation_backup_retry: bool = False) -> None:
    """Apply strict durability or explicitly selected bounded PAPER continuity."""
    try:
        backup_runtime_authority.require(conn, operation=operation, allow_continuity=True)
    except backup_runtime_authority.BackupRuntimeUnavailable as exc:
        if activation_backup_retry and type(exc) is backup_runtime_authority.BackupIntegrityBusy:
            raise journal.ActivationBackupEntryBusy(str(exc)) from exc
        raise PaperRetryableRefused(str(exc)) from exc
    except backup_runtime_authority.BackupRuntimeRefused as exc:
        raise PaperActivationRefused(str(exc)) from exc


def _assert_concordance_witness_authority(
        state: SessionState, authorization_mode: str) -> None:
    """Prevent a prospective witness from inheriting historical authority."""
    if ((is_concordance_identity(state.strategy_identity) or is_median5(state.strategy_identity))
            and state.concordance_witness_origin
            == CONCORDANCE_WITNESS_PROSPECTIVE
            and authorization_mode != PAPER_OBSERVATION_ONLY):
        raise PaperActivationRefused(
            "prospectively formed Concordance witness state is authorized only "
            "for PAPER_OBSERVATION_ONLY; rebuild from a complete causal "
            "metadata timeline before using historically certified authority")

def _hash(value) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()

def _readiness_or_refuse(conn, *, now_et=None):
    """Recompute readiness for the named operational session.

    The exchange-local clock, not ``--through``, decides what data is owed.
    Supplying a future decision date must not make a future-dated corpus look
    current. ``now_et`` exists only as a deterministic test seam.
    """
    if now_et is None:
        now_et = datetime.now(ZoneInfo(calendar.EXCHANGE_TZ))
    report = feed_inputs.readiness(conn, today=now_et.isoformat())
    if report.ready:
        return report
    detail = "; ".join(f"{c.name}: {c.detail}" for c in report.failures)
    raise PaperRetryableRefused(f"corpus readiness failed: {detail}")

def _execution_window_or_refuse(session: date, now_et: datetime) -> None:
    """Require the actual instant to lie inside the named XNYS session."""
    opened, closed = calendar.session_window(session)
    if not (opened <= now_et < closed):
        raise PaperRetryableRefused(
            f"paper execution time {now_et.isoformat()} is outside the "
            f"certified XNYS execution window for {session}: "
            f"[{opened.isoformat()}, {closed.isoformat()}). The gateway will "
            "not queue a DAY order before the open or after the close.")

def _missed_sessions(cursor: Optional[date], through: date) -> list[str]:
    if cursor is None:
        return [through.isoformat()]
    if cursor > through:
        raise PaperActivationRefused(
            f"durable cursor {cursor} is ahead of requested session {through}")
    start = cursor + timedelta(days=1)
    return calendar.sessions_in_range(start, through) if start <= through else []

def _assert_deterministic_plan_id(plan: ExecutionPlan) -> None:
    """Prove the durable handle still names the economics stored beside it."""
    expected = f"sentinel-{plan.fingerprint()}"
    if plan.plan_id != expected:
        raise PaperActivationRefused(
            f"durable plan id {plan.plan_id!r} does not match its deterministic "
            f"economic identity {expected!r}; the stored plan is corrupt")

def _fresh_connection_factory(conn):
    """Reuse the credential-preserving, target-pinned fresh DB connection path."""
    from sentinel.guarded_administration import fresh_connection_factory

    try:
        return fresh_connection_factory(conn)
    except AuthorityRefused as exc:
        raise PaperActivationRefused(
            "paper broker authority could not construct a fresh PostgreSQL "
            "connection from the active target") from exc

def _validate_automation_grant(conn, grant: AutomationExecutionGrant):
    from sentinel.automation import store as automation_store
    from sentinel.automation.model import CycleState, LeaderPermit, reduction_continuation_observation

    grant.require_active()

    def validate_binding(control):
        if not control.enabled or control.kill_switch_engaged:
            raise PaperActivationRefused(
                "automation is disabled or its kill switch is engaged")
        bound = control.binding
        if bound is None:
            raise PaperActivationRefused("automation control has no durable binding")
        expected = (grant.broker_account_id, grant.takeover_epoch, grant.rollout_mode,
                    grant.rollout_version, grant.certificate_sha256, grant.control_generation)
        actual = (bound.broker_account_id, bound.takeover_epoch, bound.rollout_mode,
                  bound.rollout_version, bound.certificate_sha256, control.generation)
        if (actual != expected
                or grant.config_sha256 is not None and grant.config_sha256 != bound.config_sha256):
            raise PaperActivationRefused(
                "automation grant does not match durable control authority")

    placeholder = datetime.now(ZoneInfo("UTC"))
    permit = LeaderPermit(
        holder_id=grant.holder_id, fence_token=grant.fence_token,
        control_generation=grant.control_generation,
        acquired_at=placeholder, expires_at=placeholder)
    _, control = automation_store.require_leader_with_control(conn, permit, validate_control=validate_binding)
    cycle = automation_store.load_cycle(conn, grant.cycle_id)
    current_generation = cycle.control_generation == grant.control_generation
    if current_generation:
        cycle_expected = (
            grant.control_generation, grant.broker_account_id,
            grant.takeover_epoch, grant.rollout_mode, grant.rollout_version,
            grant.certificate_sha256,
        )
        cycle_actual = (
            cycle.control_generation, cycle.broker_account_id,
            cycle.takeover_epoch, cycle.rollout_mode, cycle.rollout_version,
            cycle.certificate_sha256,
        )
        if cycle_actual != cycle_expected:
            raise PaperActivationRefused(
                "automation cycle does not match its live fencing grant")
    else:
        # Only read-only recovery may cross a generation boundary. The core's
        # sole adoption operation proves that this old obligation needs
        # read-only recovery for the same deployment/account/takeover identity
        # and stamps the current live fence without rewriting its historical
        # rollout/certificate identity. A planless preflight has not crossed a
        # transport boundary; stale plan economics are never compared with
        # current authority and can never execute.
        if (grant.operation_scope != "RECOVER"
                or cycle.control_generation >= grant.control_generation
                or not automation_store.cycle_recovery_capable(cycle)
                or not automation_store.adoption_identity_matches(
                    cycle, control)
                or cycle.last_fence_token != grant.fence_token):
            raise PaperActivationRefused(
                "old-generation automation cycle lacks current fenced "
                "read-only recovery adoption")
    if grant.operation_scope == "PREPARE":
        allowed = {CycleState.PREPARING}
    elif grant.operation_scope == "RECOVER":
        allowed = {
            CycleState.DISCOVERED, CycleState.REFRESHING_DATA,
            CycleState.EXECUTING, CycleState.RECONCILING,
            CycleState.RETRY_WAIT,
        }
    else:
        allowed = {CycleState.EXECUTING, CycleState.RECONCILING,
                   CycleState.RETRY_WAIT}
    if cycle.state not in allowed:
        raise PaperActivationRefused(
            f"automation cycle state {cycle.state.value} does not permit "
            f"{grant.operation_scope.lower()} broker access")
    if (grant.operation_scope == "EXECUTE"
            and grant.reduction_only_reconciliation_id != reduction_continuation_observation(cycle)):
        raise PaperActivationRefused("automation grant differs from durable reductions-only scope")
    return control, cycle

def _validate_broker_grant(
        conn, grant, _operation: BrokerOperation, result, *, now_provider,
        strategy_provider, dual_shadow_observation_id: str | None = None,
        dual_shadow_starting_cash: Decimal | str | None = None) -> None:
    """Fresh database-only grant proof run before and after every broker read."""
    from sentinel.handover import require_owned_binding

    binding = require_owned_binding(conn)
    reported = (result.identity if isinstance(result, BrokerAccountSnapshot)
                else result if isinstance(result, BrokerAccountIdentity)
                else None)
    if reported is not None and not binding.identity.matches_account(reported):
        raise PaperActivationRefused(
            "broker result identity does not match the durable binding")
    rollout = load_rollout_state(conn)
    now_et = now_provider()
    if now_et.tzinfo is None:
        raise PaperActivationRefused("broker authority clock is timezone-naive")
    current = feed_inputs.require_current(conn)
    frontier = feed_inputs.frontier(conn, current)
    runtime_strategy = dict(strategy_provider())

    if isinstance(grant, AutomationExecutionGrant):
        _control, cycle = _validate_automation_grant(conn, grant)
        if (binding.broker_account_id != grant.broker_account_id
                or binding.takeover_epoch != grant.takeover_epoch):
            raise PaperActivationRefused(
                "automation grant account/takeover identity is stale")
        decision_session = cycle.decision_session
        if grant.operation_scope == "EXECUTE":
            dual_mode = (
                dual_shadow_observation_id is not None
                and dual_shadow_starting_cash is not None)
            if dual_mode:
                plan = _latest_plan_or_refuse(conn)
                if plan is None:
                    raise PaperActivationRefused(
                        "dual broker guard has no current PAPER plan")
                from sentinel import dual_reconciliation
                try:
                    from sentinel import structural_verification
                    compact = structural_verification.active()
                    if compact:
                        shadow, sizing = dual_plan_authority._rederive_guard_plan(
                            conn, plan=plan, binding=binding, rollout_state=rollout,
                            observation_id=str(dual_shadow_observation_id),
                            starting_cash=dual_shadow_starting_cash)
                    else:
                        shadow = dual_reconciliation.verified_shadow_intent(
                            conn, decision_session=plan.decision_session,
                            observation_id=str(dual_shadow_observation_id),
                            starting_cash=dual_shadow_starting_cash)
                except (
                        dual_reconciliation.DualReconciliationPending,
                        dual_reconciliation.DualReconciliationRefused) as exc:
                    raise PaperActivationRefused(
                        f"dual broker guard shadow authority refused: {exc}") from exc
                except dual_plan_authority.DualPlanAuthorityRefused as exc:
                    raise PaperActivationRefused(
                        f"dual broker guard sizing authority refused: {exc}") from exc
                # The private path returns only fields bound to the canonical
                # proof; public/unscoped calls retain their full state verifier.
                state = shadow.state
                try:
                    if not compact:
                        sizing = dual_plan_authority.rederive_plan(
                            conn, plan=plan, binding=binding,
                            rollout_state=rollout,
                            expected_shadow_result=shadow)
                except dual_plan_authority.DualPlanAuthorityRefused as exc:
                    raise PaperActivationRefused(
                        f"dual broker guard sizing authority refused: {exc}") from exc
            else:
                state, plan, _cursor = _state_and_plan_or_refuse(conn)
            if (cycle.plan_id != plan.plan_id
                    or cycle.plan_fingerprint != plan.fingerprint()):
                raise PaperActivationRefused(
                    "automation cycle does not name the durable current plan")
            _readiness_or_refuse(conn, now_et=now_et)
            _execution_window_or_refuse(plan.effective_session, now_et)
            _assert_plan_authorities(
                conn, state=state, plan=plan, binding=binding,
                pinned=current, frontier=str(frontier), today=now_et.date(),
                runtime_identity=runtime_strategy, rollout=rollout,
                verified_state_sha256=sizing["state_sha256"] if dual_mode else None,
                retained_shadow=dual_mode)
            if _operation is BrokerOperation.SUBMIT:
                _protected_allocation_or_refuse(
                    conn, plan=plan, shadow_equity=(
                        sizing.get("shadow_equity") if dual_mode else None), state=state,
                    retained_targets=sizing.get("retained_targets") if dual_mode else None)
            return
        if grant.operation_scope == "RECOVER":
            feed_inputs.coherent(conn)
            return
    elif isinstance(grant, PaperPreparationGrant):
        if binding.broker_account_id != grant.expected_account:
            raise PaperActivationRefused(
                "paper preparation grant account is stale")
        decision_session = grant.decision_session
    elif isinstance(grant, ManualExecutionGrant):
        state, plan, _cursor = _state_and_plan_or_refuse(conn)
        if (grant.confirm_paper_account != binding.broker_account_id
                or grant.confirm_plan_id != plan.plan_id
                or grant.confirm_effective_session != plan.effective_session):
            raise PaperActivationRefused(
                "manual execution grant no longer names current authority")
        _readiness_or_refuse(conn, now_et=now_et)
        _execution_window_or_refuse(plan.effective_session, now_et)
        _assert_plan_authorities(
            conn, state=state, plan=plan, binding=binding, pinned=current,
            frontier=str(frontier), today=now_et.date(),
            runtime_identity=runtime_strategy, rollout=rollout)
        if _operation is BrokerOperation.SUBMIT:
            _protected_allocation_or_refuse(conn, plan=plan, state=state)
        return
    else:                                                       # pragma: no cover
        raise PaperActivationRefused("unknown guarded broker grant")

    # Full readiness was computed once by prepare_paper_plan while the
    # originating connection holds publication.pinned()'s session-level shared
    # advisory lock.  That lock excludes ingest/publication writers for the
    # whole preparation. Fresh guard connections still recheck the cheap
    # publication/frontier/calendar identity before every broker read, but must
    # not rescan the corpus just to prove a fact the retained pin cannot change.
    latest_closed = calendar.latest_closed_session(now_et)
    if (decision_session.isoformat() != latest_closed
            or str(frontier) != decision_session.isoformat()):
        raise PaperActivationRefused(
            "preparation grant no longer names the latest closed published "
            "XNYS session")

def _protected_allocation_or_refuse(conn, *, plan, state, shadow_equity=None, retained_targets=None):
    from sentinel.execution import protected_limits, target_reprojection
    policy = protected_limits.ProtectedLimitPolicy.from_env()
    if policy is None:
        return
    from sentinel.execution.states import CommandState
    current_binding = binding_mod.require(conn)
    pending = journal.load_commands(
        conn, current_binding.identity, plan_id=plan.plan_id,
        states=(CommandState.SEND_PENDING,))
    if not any(command.side.value == "BUY" for command in pending):
        return
    projection = target_reprojection.load_projection(conn, plan_id=plan.plan_id)
    if projection is None:
        raise PaperActivationRefused("protected BUY allocation is absent")
    protected_limits.validate_projection(projection, require_current_policy=True)
    if projection.opening_sizing.get("retained_targets") != retained_targets:
        raise PaperActivationRefused("protected allocation differs from retained share authority")
    from sentinel.core.decision import _shadow_equity
    expected = Decimal(str(shadow_equity)) if shadow_equity is not None else _shadow_equity(state)
    if Decimal(projection.opening_sizing["shadow_equity"]) != expected:
        raise PaperActivationRefused("protected allocation scale differs from canonical equity")
    protected_limits._validate_allocation(projection,
        protected_limits.PriorCloseReferences.from_dict(projection.opening_sizing["references"]),
        policy, plan=plan)


def _market_buy_candidate_or_refuse(conn, *, plan, projection, deployment,
                                    observation, client_key, instrument,
                                    quantity, order_terms, estimate, session, notional=None,
                                    cash_ceiling=None, reservation=None):
    """Bind the exact pending command to its singleton or reserved funding proof."""
    from fractions import Fraction
    from sentinel.execution import commands, market_buy_sizing, target_reprojection
    from sentinel.execution.contract import OrderTerms, Side
    from sentinel.execution.protected_funding import _require_writer
    from sentinel.execution.states import CommandState
    from sentinel.execution.guarded import OrderEvidenceNotReady

    _require_writer(conn)
    durable_plan = _latest_plan_or_refuse(conn)
    if (durable_plan is None or durable_plan.plan_id != plan.plan_id
            or durable_plan.fingerprint() != plan.fingerprint()
            or binding_mod.require(conn).identity != deployment
            or session != plan.effective_session):
        raise PaperActivationRefused("market BUY plan, account or session changed")
    _assert_deterministic_plan_id(durable_plan)
    try:
        dual_plan_authority.require_current_buy_policy(conn, plan=durable_plan)
    except dual_plan_authority.DualPlanAuthorityRefused as exc:
        raise PaperActivationRefused(str(exc)) from exc
    target_reprojection.assert_projection(
        conn, plan=durable_plan, projection=projection, through_session=session)
    market_buy_sizing.validate_projection(
        projection, require_current_policy=True, plan=durable_plan)
    if (not observation.is_complete
            or not deployment.matches_account(observation.account_identity)
            or (reservation is None and any(order.is_working for order in observation.orders))):
        raise OrderEvidenceNotReady("market BUY requires a quiescent account observation")
    in_flight = journal.in_flight_commands(conn, deployment)
    if reservation is None and (len(in_flight) != 1 or in_flight[0].client_key != client_key):
        raise OrderEvidenceNotReady("market BUY requires its exact key as the only unresolved order")
    candidate = next((c for c in in_flight if c.client_key == client_key), None)
    if candidate is None:
        raise OrderEvidenceNotReady("market BUY lacks its exact unresolved command")
    if reservation is not None:
        from sentinel.execution.market_reservation_record import member_matches, principal
        facts = reservation['members'].get(client_key)
        if (facts is None or not member_matches(candidate, facts)
                or reservation["plan"] != plan.fingerprint()
                or reservation["projection"] != projection.fingerprint()
                or reservation["deployment"] != deployment.to_dict()):
            raise PaperActivationRefused("market BUY differs from the authoritative dollar reservation")
    if (candidate.state is not CommandState.SEND_PENDING
            or candidate.identity.deployment != deployment
            or candidate.identity.plan_id != plan.plan_id
            or candidate.side is not Side.BUY
            or candidate.instrument != instrument or candidate.quantity != quantity
            or candidate.notional != notional
            or candidate.order_terms != order_terms or order_terms != OrderTerms()
            or candidate.broker_order_id is not None or candidate.filled_quantity != 0):
        raise PaperActivationRefused("pending market BUY differs from the exact durable command")
    if reservation is not None:
        from sentinel.execution.market_buy_policy import MARKET_BUY_HEADROOM
        from sentinel.execution.guarded import InsufficientPurchaseCash
        if Fraction(estimate) > Fraction(principal(facts)) + Fraction(MARKET_BUY_HEADROOM):
            raise InsufficientPurchaseCash('current purchase estimate exceeds its reserved allocation')
    from sentinel.execution import fractional_progress
    if fractional_progress.is_fractional(projection):
        progress = fractional_progress.derive(conn, projection=projection,
            deployment=deployment, ignore_key=client_key)
        delta = fractional_progress.delta_from_fulfillment(progress,
            security_id=instrument.security_id, observation=observation)
        budget = progress.budgets.get(instrument.security_id)
        if (budget is None or instrument.security_id in progress.blocked
                or not delta.is_increase or Fraction(estimate) > Fraction(budget)):
            raise OrderEvidenceNotReady("purchase exceeds its evidenced remaining allocation")
        if notional is not None:
            if (delta.notional is None or quantity is not None or
                    fractional_progress.funded_notional(delta.notional, cash_ceiling) != notional):
                raise PaperActivationRefused("dollar BUY differs from its immutable remaining allocation")
        elif delta.notional is None:
            if quantity != delta.quantity:
                raise PaperActivationRefused("fallback BUY differs from its original share remainder")
        elif any(c.security_id == instrument.security_id and c.notional is not None
                 and c.state not in {CommandState.PLANNED, CommandState.SUPERSEDED}
                 for c in progress.commands):
            raise PaperActivationRefused("attempted dollar purchase cannot change denomination")
        return
    delta = commands.compute_delta(
        security_id=instrument.security_id,
        desired=projection.target_basket.get(instrument.security_id, Decimal(0)),
        observation=observation, min_increment=Decimal(1))
    if not delta.is_increase or delta.quantity != quantity:
        raise PaperActivationRefused("market BUY differs from the immutable target share delta")
    budget = market_buy_sizing.entry_budget(projection, instrument.security_id)
    if budget is not None and Fraction(estimate) > budget:
        raise OrderEvidenceNotReady("estimated market BUY cost exceeds the saved entry allocation")


def _guard_broker(*, conn, broker: ExecutionBroker, grant, base_url: str,
                  now_provider, strategy_provider,
                  automation_config_sha256: str | None = None,
                  dual_shadow_observation_id: str | None = None,
                  dual_shadow_starting_cash: Decimal | str | None = None,
                  issuer_admission_check=None, market_buy_funding=None
                  ) -> GuardedExecutionBroker:
    from sentinel.structural_verification import Scope
    from sentinel.structural_verification import owned
    structural = owned(conn) or Scope(conn)

    def validate(fresh, current_grant, operation, result, strategy):
        with structural.guard(fresh):
            _validate_broker_grant(
                fresh, current_grant, operation, result,
                now_provider=now_provider,
                strategy_provider=lambda: strategy,
                dual_shadow_observation_id=dual_shadow_observation_id,
                dual_shadow_starting_cash=dual_shadow_starting_cash)

    guard = build_fresh_execution_guard(
        connection_factory=_fresh_connection_factory(conn),
        paper_base_url=base_url,
        runtime_identity=system_identity.rehearsal_identity,
        strategy_identity=strategy_provider,
        validate_grant=validate,
        automation_config_sha256=automation_config_sha256,
        authority_check=require_current_authority,
        publish_operational_evidence=False,
        bind_strategy_to_grant=True)
    async def protected_funding(**kwargs):
        # The canonical membrane derives its own ceiling from committed rows.
        # Callers cannot supply a balance/proof that grants spend permission.
        from sentinel.execution import protected_funding as funding
        from .cash import _broker_cash_state_or_refuse
        current_binding = binding_mod.require(conn)
        try:
            activity = await _broker_cash_state_or_refuse(
                conn, broker=wrapped, binding=current_binding, through=now_provider())
        except PaperRetryableRefused as exc:
            raise funding.ProtectedFundingNotReady(str(exc)) from exc
        funding.validate_submission(conn, activity_state=activity, broker=wrapped, **kwargs)

    wrapped = GuardedExecutionBroker(
        inner=broker, grant=grant, guard=guard, protected_funding=protected_funding,
        issuer_admission_check=issuer_admission_check, market_buy_funding=market_buy_funding)
    from .inspection import _require_certified_paper_broker
    _require_certified_paper_broker(wrapped)
    return wrapped

def _latest_plan_or_refuse(conn):
    try:
        return journal.latest_plan(conn)
    except journal.PlanAuthorityMissing as exc:
        raise PaperActivationRefused(str(exc)) from exc


def _state_and_plan_or_refuse(conn) -> tuple[SessionState, ExecutionPlan, object]:
    plan = _latest_plan_or_refuse(conn)
    if plan is None:
        raise PaperActivationRefused("there is no durable current execution plan")
    _assert_deterministic_plan_id(plan)
    raw = catchup.resume_state(conn)
    cursor = catchup.last_processed_session(conn)
    if raw is None or cursor is None:
        raise PaperActivationRefused("the current plan has no canonical state/cursor")
    state = SessionState.from_dict(raw)
    if state.last_processed_session != cursor.isoformat():
        raise PaperActivationRefused("canonical state and cursor disagree")
    return state, plan, cursor

def _require_state_strategy(conn, state, strategy, *, retained_shadow=False, state_sha256=None):
    if state.strategy_identity == dict(strategy):
        return
    if not retained_shadow:
        raise PaperActivationRefused("durable strategy/config/source identity differs from runtime")
    from sentinel.runtime_admission import require_retained_state
    try:
        require_retained_state(conn, strategy=dict(strategy), state_strategy=state.strategy_identity,
            state_sha256=state.state_hash if state_sha256 is None else state_sha256,
            session=state.last_processed_session)
    except (RuntimeError, ValueError, KeyError) as exc:
        raise PaperActivationRefused(f"retained shadow strategy admission refused: {exc}") from exc


def _assert_plan_authorities(conn, *, state: SessionState, plan: ExecutionPlan,
                             binding, pinned, frontier: str, today: date,
                             runtime_identity: Mapping, rollout,
                             require_effective_today: bool = True,
                             verified_state_sha256: str | None = None,
                             retained_shadow: bool = False) -> None:
    _assert_deterministic_plan_id(plan)
    if plan.decision_session.isoformat() != frontier:
        raise PaperActivationRefused("plan decision session is not the current frontier")
    if require_effective_today and plan.effective_session != today:
        raise PaperActivationRefused(
            f"plan is effective {plan.effective_session}, not today {today}")
    if plan.effective_session.isoformat() != calendar.next_session(
            plan.decision_session):
        raise PaperActivationRefused("plan effective session is not next XNYS session")
    if state.last_processed_session != plan.decision_session.isoformat():
        raise PaperActivationRefused("plan session is not the canonical state cursor")
    # The dual sizing proof has already hashed this exact detached state in the
    # current synchronous guard. All other callers compute it here as before.
    state_sha256 = (verified_state_sha256 if verified_state_sha256 is not None
                    else state.state_hash)
    if state_sha256 != plan.shadow_snapshot_hash:
        raise PaperActivationRefused("plan state fingerprint is stale")
    if _hash(state.last_decision) != plan.sentinel_transition_hash:
        raise PaperActivationRefused("plan controller-transition fingerprint is stale")
    if _hash(state.strategy_identity) != plan.strategy_fingerprint:
        raise PaperActivationRefused("plan strategy fingerprint is stale")
    _require_state_strategy(conn, state, runtime_identity,
        retained_shadow=retained_shadow, state_sha256=state_sha256)
    if (plan.data_version != pinned.version
            or state.data_version != pinned.version
            or plan.publication_fingerprint != publication_fingerprint(pinned)):
        raise PaperActivationRefused("plan publication identity is stale")
    expected = binding.identity
    actual = (plan.deployment_id, plan.broker, plan.broker_account_id,
              plan.takeover_epoch)
    wanted = (expected.deployment_id, expected.broker,
              expected.broker_account_id, expected.takeover_epoch)
    if actual != wanted:
        raise PaperActivationRefused("plan account/deployment identity is stale")
    plan_rollout = (
        plan.rollout_mode, plan.rollout_version,
        plan.rollout_certificate_sha256)
    current_rollout = (
        rollout.mode.value, rollout.version, rollout.certificate_sha256)
    if plan_rollout != current_rollout:
        raise PaperActivationRefused(
            "plan rollout mode/version authority is stale")
    if (rollout.mode is RolloutMode.PINNED_1_00
            and plan.target_exposure != Decimal(1)):
        raise PaperActivationRefused(
            "pinned rollout plan target exposure is not exactly 1")
