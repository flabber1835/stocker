"""Earn the PAPER-only basis for a bounded omitted-fee reconciliation."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable
from uuid import UUID

from sentinel.execution import broker_cash, journal
from sentinel.execution.fill_integrity import load_exact_fill_rows
from sentinel.execution.omitted_fee_reconciliation import FeeBasis, MAX_AGE, baseline_hash

from .cash import _account_economics, _observation_economics, _plan_fill_cash
from .inspection import _account_or_refuse, _account_evidence_is_quiescent
from .model import PaperActivationRefused, PaperRetryableRefused
from .reconciliation_evidence import _clean_or_refuse, _settled_account_evidence_bracket


@dataclass(frozen=True)
class FeeContext:
    result: object
    actions: object
    dual_mode: bool
    clock: Callable[[], datetime]


async def qualify(conn, *, broker, binding, context: FeeContext) -> FeeBasis:
    if binding.broker != "alpaca" or not getattr(broker, "financial_activity_sse", False):
        raise PaperActivationRefused("omitted fee inference requires selected Alpaca PAPER")
    _clean_or_refuse(context.result, purpose="omitted fee initial reconciliation")
    confirmation, account, _, started, observed = await _settled_account_evidence_bracket(
        conn=conn, broker=broker, binding=binding, expected_account=binding.broker_account_id,
        deployment=binding.identity, initial_result=context.result, actions=context.actions,
        dual_mode=context.dual_mode, clock=context.clock, collect_activity=False)
    if confirmation.observation_id is None:
        raise PaperActivationRefused("omitted fee inference lacks durable reconciliation")
    plan = journal.latest_plan(conn)
    if (plan is None or (plan.deployment_id, plan.broker, plan.broker_account_id, plan.takeover_epoch)
            != (binding.deployment_id, binding.broker, binding.broker_account_id, binding.takeover_epoch)):
        raise PaperActivationRefused("omitted fee inference lacks a unique owned plan")
    prior = broker_cash.load_activity_state(conn, broker=binding.broker, account_id=binding.broker_account_id)
    baseline = broker_cash.load_plan_baseline(conn, plan_id=plan.plan_id)
    if (prior is None or prior.membership_root is None or prior.last_event_id is None
            or baseline is None or baseline.pending_postings or not baseline.activity_identity_authoritative
            or (baseline.broker, baseline.account_id) != (binding.broker, binding.broker_account_id)):
        raise PaperActivationRefused("omitted fee inference lacks complete settled cash baseline")
    commands = journal.load_commands(conn, binding.identity, plan_id=plan.plan_id)
    fill_cash = _plan_fill_cash(conn, plan=plan, deployment=binding.identity, commands=commands,
                               posted_rows=load_exact_fill_rows(conn, commands))
    try:
        native_uuid = str(UUID(account.identity.raw["id"]))
    except (KeyError, ValueError, TypeError) as exc:
        raise PaperActivationRefused("omitted fee inference lacks native account identity") from exc
    book_hash = broker_cash._digest(_observation_economics(confirmation.observation))
    account_hash = broker_cash._digest(_account_economics(account))

    async def confirm():
        before = await broker.account_snapshot()
        _account_or_refuse(before, binding, binding.broker_account_id)
        observation = await broker.observe()
        after = await broker.account_snapshot()
        _account_or_refuse(after, binding, binding.broker_account_id)
        accepted = context.clock()
        if (not started <= observed <= accepted or accepted - started > MAX_AGE
                or not _account_evidence_is_quiescent(conn, deployment=binding.identity, observation=observation)
                or broker_cash._digest(_observation_economics(observation)) != book_hash
                or any(broker_cash._digest(_account_economics(item)) != account_hash for item in (before, after))
                or any(item.identity.raw.get("id") != native_uuid for item in (before, after))):
            raise PaperRetryableRefused("omitted fee account/book changed or evidence became stale")
        return accepted

    return FeeBasis(
        account_id=binding.broker_account_id, native_uuid=native_uuid, plan_id=plan.plan_id,
        plan_sha256=broker_cash._digest(journal._plan_economics(plan)),
        baseline_sha256=baseline_hash(broker_cash._plan_baseline_row(conn, plan.plan_id)),
        baseline_total=baseline.balance_total, fill_cash=fill_cash,
        prior_membership=prior.membership_root, prior_event_id=prior.last_event_id,
        observation_id=confirmation.observation_id, book_sha256=book_hash,
        observation_sha256=broker_cash._digest(journal.load_observation_payload(conn, confirmation.observation_id)),
        account_sha256=account_hash, observed_cash=account.cash,
        started_at=started, observed_at=observed, confirm=confirm)
