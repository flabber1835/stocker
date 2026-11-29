"""Canonical deterministic transition for one production session.

This module contains no database, clock, persistence, execution, or broker
seam. Production and certification both call :func:`advance_session` with a
fully published session snapshot and a prior production state envelope.
"""
from __future__ import annotations

from dataclasses import asdict
from copy import deepcopy
import hashlib
import json
from typing import Mapping

from stock_strategy_shared.wealth_core.adapter import PendingOrder
from stock_strategy_shared.wealth_core.eligibility import EligibilityConfig
from stock_strategy_shared.wealth_core.engine import Reason, WealthCoreConfig
from stock_strategy_shared.wealth_core.ledger import EventType, Ledger
from stock_strategy_shared.wealth_core.live import plan_session
from stock_strategy_shared.wealth_core.state import PortfolioState

from sentinel.breadth.classifier import session_breadth
from sentinel.controller.concordance import (
    advance_recent_leadership,
    is_concordance_identity,
    state_from_dict as leadership_state_from_dict,
    state_to_dict as leadership_state_to_dict,
)
from sentinel.controller.concordance_parent import (
    STRATEGY_ID as CONCORDANCE_PARENT_STRATEGY_ID,
)
from sentinel.controller.frozen_rule import ControllerConfig
from sentinel.controller.ldrc import (
    ldrc_step,
    state_from_dict as ldrc_state_from_dict,
    state_to_dict as ldrc_state_to_dict,
)
from sentinel.controller.machine import Controller, Observation
from sentinel.core.session import (
    ENVELOPE_VERSION,
    REQUIRED_IDENTITY_FIELDS,
    PublishedSession,
    SessionState,
    _bounded_evidence,
    _bounded_last_known,
    _feed_from_dict,
    _feed_to_dict,
    _path_dependent_security_ids,
    _price_dependent_security_ids,
    FEED_DEPENDENCY_POLICY_V2,
    _period_return,
    _restore_missing_feed_anchors,
    holdings_from_shadow,
)
from sentinel.regime.spy import dated_spy_regime
from sentinel.controller import median5 as median5_controller


def _retained_state_inputs(feed, last_known, wealth_core, pending, median5_state,
                           running_identity, feed_dependency_policy):
    """Bound the new state without rewriting historical restart images."""
    from sentinel.core import window_policy

    retained = _path_dependent_security_ids(wealth_core, pending)
    marks = retained
    excluded = set()
    if (window_policy.enabled(running_identity)
            and feed_dependency_policy == FEED_DEPENDENCY_POLICY_V2):
        marks = _price_dependent_security_ids(wealth_core, pending)
        retained = marks | set((median5_state or {}).get('selected', ()))
        excluded = set(wealth_core.get('security_cooldowns') or {}) - retained
    return (_feed_to_dict(feed, retained, excluded_security_ids=excluded),
            _bounded_last_known(last_known, marks))


def advance_session(
    prior: SessionState | Mapping,
    published: PublishedSession,
    *,
    controller_config: ControllerConfig,
    strategy_identity: Mapping,
    wealth_config: WealthCoreConfig | None = None,
    eligibility_config: EligibilityConfig | None = None,
    concordance_audit=None,
) -> SessionState:
    """Return the next production state for exactly one published session."""
    env = (
        prior
        if isinstance(prior, SessionState)
        else SessionState.from_dict(prior)
    )
    if env.version != ENVELOPE_VERSION:
        raise ValueError(
            f"unsupported production state version {env.version!r}"
        )
    running_identity = dict(strategy_identity)
    missing = REQUIRED_IDENTITY_FIELDS - set(running_identity)
    if missing:
        raise ValueError(
            "running strategy identity is incomplete: "
            + ", ".join(sorted(missing))
        )
    if (
        running_identity["strategy"] != controller_config.strategy_id
        or running_identity["controller_rule_sha256"]
        != controller_config.digest
    ):
        raise ValueError(
            "running strategy/controller identity disagrees with configuration"
        )
    if env.strategy_identity != running_identity:
        from sentinel.economic_migration import require_transition
        require_transition(env, running_identity, published.strategy_transition)
    median5 = median5_controller.enabled(running_identity)
    if median5:
        expected_wealth = median5_controller.wealth_config(running_identity)
        if controller_config != median5_controller.controller_config(running_identity):
            raise ValueError("Median-5 controller configuration differs from frozen profile")
    else:
        expected_wealth = WealthCoreConfig()
    wealth = wealth_config or expected_wealth
    elig = eligibility_config or EligibilityConfig()
    def config_digest(value):
        return hashlib.sha256(json.dumps(asdict(value), sort_keys=True,
                                         separators=(",", ":")).encode()).hexdigest()
    for name, value, default in (("wealth_core_config_sha256", wealth, expected_wealth),
                                  ("eligibility_config_sha256", elig, EligibilityConfig())):
        signed = running_identity.get(name)
        if (signed is not None and signed != config_digest(value)) or (signed is None and value != default):
            raise ValueError("economic configuration is not bound to strategy identity: " + name)
    if median5 and (wealth != expected_wealth or elig != EligibilityConfig()):
        raise ValueError("Median-5 economic profile cannot be overridden")
    concordance = is_concordance_identity(running_identity)
    if (
        concordance
        and controller_config.strategy_id != CONCORDANCE_PARENT_STRATEGY_ID
    ):
        raise ValueError(
            "Concordance overlay requires the versioned hardened 30pp parent"
        )
    if (
        env.last_processed_session
        and published.session <= env.last_processed_session
    ):
        raise ValueError("production sessions must advance strictly")
    if (
        env.data_version is not None
        and published.data_version < env.data_version
    ):
        raise ValueError("corpus publication version moved backwards")

    from sentinel.core.history import require_history_compatible, FORMATION_SCHEMA
    from sentinel.core import window_policy
    if env.feed_dependency_policy is not None and not window_policy.enabled(running_identity):
        raise ValueError('CURRENT_WINDOW_DEPENDENCY_POLICY_REQUIRES_CURRENT_WINDOW')
    if ((published.history_proof or {}).get('schema') == FORMATION_SCHEMA
            and not window_policy.formed(running_identity)):
        raise ValueError('CURRENT_WINDOW_FORMATION_POLICY_REQUIRED')
    if ((published.history_proof or {}).get('schema') == 'sentinel.current-window-continuity/1'
            and not window_policy.enabled(running_identity)):
        raise ValueError('CURRENT_WINDOW_POLICY_REQUIRED')
    require_history_compatible(
        prior_version=env.data_version,
        last_processed_session=env.last_processed_session,
        version=published.data_version, proof=published.history_proof,
        prior_state_sha256=(env.state_hash if (published.history_proof or {}).get("schema")
                            in ("sentinel.rolling-continuity/1", "sentinel.current-window-continuity/1", FORMATION_SCHEMA) else None),
        session=published.session)
    state = PortfolioState.from_dict(env.wealth_core)
    pending = [PendingOrder.from_dict(item) for item in env.pending]
    ledger = Ledger.from_dict(env.ledger)
    cash_audit = None
    if published.cash_distributions is not None:
        from sentinel.core.cash_distributions import apply
        cash_audit = apply(published.cash_distributions, prior=env, published=published,
                           state=state, ledger=ledger, lag=wealth.dividend_settlement_lag_sessions)
    from sentinel.core.spinoffs import apply_supported_entitlements
    spinoff_audit = apply_supported_entitlements(
        state, published.spinoff_distributions, bars=published.bars,
        ledger=ledger, config=wealth)
    last_known = dict(env.last_known)
    feed = _feed_from_dict(env.feed, published.meta, elig)
    feed_dependency_policy = env.feed_dependency_policy
    if window_policy.enabled(running_identity):
        from sentinel.core.window_material import (
            FEATURE_SCHEMA, LEGACY_FEATURE_SCHEMA, install)
        if published.window_features is None:
            raise ValueError('CURRENT_WINDOW_FEATURES_REQUIRED')
        feature_schema = published.window_features.get('schema')
        if feature_schema == FEATURE_SCHEMA:
            feed_dependency_policy = FEED_DEPENDENCY_POLICY_V2
        elif feature_schema == LEGACY_FEATURE_SCHEMA:
            if env.feed_dependency_policy is not None:
                raise ValueError('CURRENT_WINDOW_DEPENDENCY_POLICY_DOWNGRADE')
            feed_dependency_policy = None
        else:
            raise ValueError('CURRENT_WINDOW_FEATURE_SCHEMA_REQUIRED')
        feed = install(feed, prior=env, published=published)
    elif published.window_features is not None:
        raise ValueError('CURRENT_WINDOW_POLICY_REQUIRED')
    elif median5 and env.data_version is not None and published.data_version != env.data_version:
        for sid, series in feed.series.items():
            series.reconcile_signal_basis(published.signal_basis_anchors.get(sid))
    _restore_missing_feed_anchors(feed, published)
    ledger_event_boundary = len(ledger.events)
    plan = plan_session(
        session=published.session,
        bars=published.bars,
        meta=published.meta,
        state=state,
        pending=pending,
        ledger=ledger,
        last_known=last_known,
        feed=feed,
        cfg=wealth,
        eligibility_cfg=elig,
        terminal_events=published.terminal_events,
    )

    completed_stops = [
        event
        for event in ledger.events[ledger_event_boundary:]
        if event.session == published.session
        and event.event_type is EventType.SELL
        and event.reason == Reason.EXIT_TRAILING_STOP.value
    ]

    if not median5:
        held = holdings_from_shadow(state, feed, published.sectors)
        breadth = session_breadth(held)
    median5_state = deepcopy(env.median5)
    if median5:
        from sentinel.controller.median5_breadth import breadth as peer_breadth
        if median5_state is None:
            raise ValueError("Median-5 controller state is absent")
        if not published.spy_sessions or published.spy_sessions[-1] != published.session:
            raise ValueError("Median-5 requires current dated SPY observations")
        close = float(published.spy_closeadj[-1])
        previous = (float(published.spy_closeadj[-2])
                    if len(published.spy_closeadj) >= 2 else None)
        mv = close/previous-1 if previous is not None and previous > 0 else None
        if window_policy.enabled(running_identity):
            values = list(published.spy_closeadj)
            median5_state['spy_history'] = [
                [feed._session_index-len(values)+1+i, float(value),
                 float(value)/float(values[i-1])-1 if i else None]
                for i, value in enumerate(values)][-254:]
        else:
            median5_state["spy_history"] = (median5_state["spy_history"] + [
                [feed._session_index, close, mv]])[-254:]
        median5_controller.remember_peer_keys(median5_state, published.meta)
        breadth, held = peer_breadth(state, feed, median5_state["spy_history"], median5_state["peer_keys"])
    navs = list(env.shadow_nav_history)
    nav = float(plan.estimated_equity)
    navs.append(nav)
    navs = navs[-41:]
    peak = max(float(env.shadow_peak_nav), nav)
    stops = list(env.trailing_stop_sessions)
    stops.extend([published.session] * len(completed_stops))
    recent_sessions = (
        list(env.controller_session_history) + [published.session]
    )[-20:]
    recent_session_set = set(recent_sessions)
    stops = [
        stop_session
        for stop_session in stops
        if stop_session in recent_session_set
    ]
    damaged = list(env.breadth_history) + [breadth.damaged_breadth]
    regime = dated_spy_regime(
        published.spy_sessions,
        published.spy_closeadj,
        decision_session=published.session,
        expected_sessions=published.spy_expected_sessions,
    )
    observation = Observation(
        session=published.session,
        shadow_nav=nav,
        damaged_breadth=breadth.damaged_breadth,
        green_breadth=breadth.green_breadth,
        shadow_drawdown=(nav / peak - 1.0 if peak else None),
        shadow_r5=_period_return(navs, 5),
        shadow_r10=_period_return(navs, 10),
        shadow_r20=_period_return(navs, 20),
        shadow_r40=_period_return(navs, 40),
        damaged_breadth_delta5=(
            damaged[-1] - damaged[-6] if len(damaged) >= 6 else None
        ),
        spy_r20=regime.spy_r20,
        spy_vol_ratio=regime.spy_vol_ratio,
    )
    observation = Observation(
        **{**asdict(observation), "stops20": len(stops)}
    )
    controller = Controller(controller_config)
    controller_state, native_decision = controller.step(
        observation=observation,
        state=env.controller,
    )
    decision = native_decision.to_dict()
    recent_leadership_state = env.recent_leadership
    ldrc_state = env.ldrc
    concordance_evidence = {}
    if median5:
        from sentinel.controller import terminal_returns
        median5_state, witness_decision = median5_controller.witness(
            median5_state, session=published.session,
            candidates=plan.leadership_candidates, closes=plan.signal_closes,
            terminals={t.security_id for t in published.terminal_events},
            terminal_values=terminal_returns.values(prior=env, published=published))
        from sentinel.controller import ex3_v6
        recover = ex3_v6.recover if ex3_v6.enabled(running_identity) else median5_controller.recover
        from sentinel.controller import champion_config
        if champion_config.enabled(running_identity):
            recover = champion_config.recover
        median5_state, overlay_decision = recover(
            state=median5_state, native=native_decision.target_core_exposure,
            wc_drawdown=observation.shadow_drawdown,
            recent_r20=witness_decision["recent_r20"],
            recent_r40=witness_decision["recent_r40"],
            spy_r20=regime.spy_r20, wc_r20=observation.shadow_r20)
        decision = {**decision,
                    "native_target_core_exposure": native_decision.target_core_exposure,
                    "target_core_exposure": overlay_decision["desired_allocation"],
                    "ldrc": overlay_decision}
        concordance_evidence = {"native_controller": native_decision.to_dict(),
                                "recent_leadership": witness_decision,
                                "ldrc": overlay_decision}
    if concordance:
        witness_before = leadership_state_from_dict(
            env.recent_leadership or {}
        )
        witness_after, witness_decision = advance_recent_leadership(
            session=published.session,
            candidate_rows=plan.leadership_candidates,
            eligible_universe_count=plan.eligible_universe_count,
            signal_closes=plan.signal_closes,
            state=witness_before,
        )
        overlay_before = ldrc_state_from_dict(env.ldrc or {})
        overlay_after, overlay_decision = ldrc_step(
            session=published.session,
            native_allocation=native_decision.target_core_exposure,
            effective_native_allocation=overlay_before.previous_native_allocation,
            wc_drawdown=observation.shadow_drawdown,
            recent_r20=witness_decision.recent_r20,
            recent_r40=witness_decision.recent_r40,
            spy_r20=regime.spy_r20,
            state=overlay_before,
        )
        if (
            overlay_decision.desired_allocation
            > native_decision.target_core_exposure + 1e-15
        ):
            raise AssertionError("Concordance cannot increase native exposure")
        if concordance_audit is not None:
            concordance_audit(
                session=published.session,
                candidate_rows=tuple(plan.leadership_candidates),
                eligible_universe_count=plan.eligible_universe_count,
                signal_closes=dict(plan.signal_closes),
                native_allocation=native_decision.target_core_exposure,
                effective_native_allocation=(
                    overlay_before.previous_native_allocation
                ),
                wc_drawdown=observation.shadow_drawdown,
                spy_r20=regime.spy_r20,
                production_witness_decision=asdict(witness_decision),
                production_witness_state=leadership_state_to_dict(
                    witness_after
                ),
                production_ldrc_decision=asdict(overlay_decision),
                production_ldrc_state=ldrc_state_to_dict(overlay_after),
                production_final_allocation=overlay_decision.desired_allocation,
            )
        decision = {
            **decision,
            "native_target_core_exposure": (
                native_decision.target_core_exposure
            ),
            "target_core_exposure": overlay_decision.desired_allocation,
            "ldrc": asdict(overlay_decision),
        }
        recent_leadership_state = leadership_state_to_dict(witness_after)
        ldrc_state = ldrc_state_to_dict(overlay_after)
        concordance_evidence = {
            "native_controller": native_decision.to_dict(),
            "recent_leadership": asdict(witness_decision),
            "recent_leadership_readiness": {
                "history_sessions": len(witness_after.session_history),
                "r20_available": witness_decision.recent_r20 is not None,
                "r40_available": witness_decision.recent_r40 is not None,
            },
            "ldrc": asdict(overlay_decision),
        }
    from sentinel.controller import owned_impairment
    owned_state = env.owned_impairment
    owned_impairment.validate(running_identity, owned_state, expected_session=env.last_processed_session)
    if owned_impairment.enabled(running_identity):
        owned_state, owned_evidence = owned_impairment.step(
            observation=observation, base_target=decision["target_core_exposure"], state=owned_state)
        decision = {**decision, "champion_target_core_exposure": decision["target_core_exposure"],
                    "target_core_exposure": owned_evidence["target"],
                    "reason": decision["reason"] + "|" + owned_evidence["reason"],
                    "owned_impairment": owned_evidence}
        concordance_evidence["owned_impairment"] = owned_evidence
    evidence = {
        **({"median5_eligible_population": plan.eligible_universe_count}
           if median5 else {}),
        "observation": asdict(observation),
        "breadth": {
            "denominator": breadth.denominator,
            "greens": breadth.greens,
            "ambers": breadth.ambers,
            "reds": breadth.reds,
            "holdings": [asdict(holding) for holding in held],
        },
        "wealth_core": _bounded_evidence(
            {"wealth_core": plan.to_dict()}
        )["wealth_core"],
        **({"spinoffs": list(spinoff_audit)} if spinoff_audit else {}),
        **({'cash_distributions': cash_audit} if cash_audit is not None else {}),
        **concordance_evidence,
    }
    wealth_core = state.to_dict()
    pending_state = [item.to_dict() for item in pending]
    feed_image, last_known_image = _retained_state_inputs(
        feed, last_known, wealth_core, pending_state, median5_state, running_identity,
        feed_dependency_policy)
    return SessionState(
        wealth_core=wealth_core,
        pending=pending_state,
        ledger=ledger.to_dict(),
        last_known=last_known_image,
        feed=feed_image,
        controller=controller_state,
        shadow_nav_history=navs,
        shadow_peak_nav=peak,
        trailing_stop_sessions=stops,
        controller_session_history=recent_sessions,
        breadth_history=damaged[-6:],
        last_processed_session=published.session,
        data_version=published.data_version,
        strategy_identity=running_identity,
        last_decision=decision,
        last_evidence=evidence,
        recent_leadership=recent_leadership_state,
        ldrc=ldrc_state,
        concordance_witness_origin=env.concordance_witness_origin,
        median5=median5_state,
        owned_impairment=owned_state,
        feed_dependency_policy=feed_dependency_policy,
    )


__all__ = ["advance_session"]
