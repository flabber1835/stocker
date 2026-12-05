"""Paper reconciliation evidence and settled account observation."""

from __future__ import annotations

from sentinel.execution import reconcile as reconciliation

from sentinel.execution.contract import (
    BrokerAccountIdentity,
    BrokerAccountSnapshot,
    BrokerInstrument,
    BrokerObservation,
    ExecutionBroker,
    MalformedBrokerEvidence,
)
from sentinel.execution.identity import is_sentinel_key

from sentinel.execution.states import RuntimeState

from .model import (
    PaperActivationRefused,
    PaperDataIntegrityRefused,
    PaperRetryableRefused,
)

from .inspection import (
    _account_evidence_is_quiescent,
    _account_or_refuse,
)

from .cash import (
    _observation_economics,
    _account_economics,
    _broker_cash_state_or_refuse,
)


def _native_fill_integrity_or_refuse(result, *, purpose: str) -> None:
    if getattr(result, "native_fill_integrity_refused", False):
        raise PaperDataIntegrityRefused(
            f"{purpose} refused retained native fill evidence: {result.detail}")


def _clean_or_refuse(result, *, purpose: str, allow_restrictions: bool = False) -> BrokerObservation:
    _native_fill_integrity_or_refuse(result, purpose=purpose)
    observation = result.observation
    replaced = sorted(
        order.broker_order_id
        for order in (() if observation is None else observation.orders)
        if (is_sentinel_key(order.client_key)
            and getattr(order, "external_replacement", False)))
    if replaced:
        raise PaperActivationRefused(
            f"{purpose} observed Sentinel order(s) with unauthorized broker "
            "replacement economics; all broker mutations are blocked: "
            + ", ".join(replaced[:8]))
    if (result.runtime_state is not RuntimeState.RUNNING
            or not (result.clean or (allow_restrictions and result.transport_ready))
            or observation is None or not observation.is_complete):
        error = (PaperRetryableRefused
                 if (result.runtime_state in {
                     RuntimeState.BROKER_DEGRADED, RuntimeState.RECONCILING}
                     or (observation is not None
                         and not observation.is_complete))
                 else PaperActivationRefused)
        raise error(
            f"{purpose} requires COMPLETE, RUNNING, clean reconciliation; "
            f"got {result.runtime_state.value}: {result.detail}")
    return observation


def _transport_observation_or_refuse(result, *, purpose="paper execution"):
    return _clean_or_refuse(result, purpose=purpose, allow_restrictions=True)

def _dual_mutation_observation_or_refuse(result) -> BrokerObservation:
    """Dual PAPER never mutates an unexplained or externally replaced book."""
    return _clean_or_refuse(
        result, purpose="informational dual PAPER mutation", allow_restrictions=True)

async def _settled_account_evidence_bracket(
        *, conn, broker: ExecutionBroker, binding, expected_account: str,
        deployment, initial_result, actions, dual_mode: bool, clock,
        allow_restrictions: bool = False, owned_sales=None, collect_activity: bool = True):
    """Bracket a second complete book read with stable account snapshots."""
    initial_observation = initial_result.observation
    if allow_restrictions:
        _clean_or_refuse(initial_result, purpose="initial market funding evidence",
                         allow_restrictions=True)
    if not _account_evidence_is_quiescent(
            conn, deployment=deployment, observation=initial_observation) and not (
                owned_sales and owned_sales(initial_observation)):
        raise PaperRetryableRefused(
            "account evidence remains pending while broker work is in flight")
    started_at = clock()
    before = await broker.account_snapshot()
    _account_or_refuse(before, binding, expected_account)
    confirmation = await reconciliation.reconcile(
        broker=broker, conn=conn, binding=None,
        deployment=deployment, actions=actions,
        informational_current_book=dual_mode)
    confirmed_observation = _clean_or_refuse(
        confirmation, purpose="settled account evidence bracket",
        allow_restrictions=allow_restrictions)
    if allow_restrictions and (
            initial_result.expected != confirmation.expected
            or initial_result.restricted_securities != confirmation.restricted_securities):
        raise PaperRetryableRefused(
            "owned share units or restrictions changed inside the market funding bracket")
    if not _account_evidence_is_quiescent(
            conn, deployment=deployment,
            observation=confirmed_observation) and not (owned_sales and owned_sales(confirmed_observation)):
        raise PaperRetryableRefused(
            "account evidence bracket observed broker work in flight")
    after = await broker.account_snapshot()
    observed_at = clock()
    _account_or_refuse(after, binding, expected_account)
    if (_observation_economics(initial_observation)
            != _observation_economics(confirmed_observation)):
        raise PaperRetryableRefused(
            "order/position endpoints changed inside the account evidence "
            "bracket; re-observation is required")
    if _account_economics(before) != _account_economics(after):
        raise PaperRetryableRefused(
            "account endpoint changed inside the order/position evidence "
            "bracket; re-observation is required")
    activity = (await _broker_cash_state_or_refuse(
        conn, broker=broker, binding=binding, through=observed_at) if collect_activity else None)
    return confirmation, after, activity, started_at, observed_at
