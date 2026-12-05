"""Bounded, explicit PAPER fee inference in the canonical cash ledger."""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any, Awaitable, Callable, Literal

from pydantic import BaseModel, ConfigDict, model_validator

from sentinel.execution import broker_cash as cash, journal
from sentinel.execution.contract import Completeness
from sentinel.execution.numeric import exact_decimal

PREFIX = "broker-cash-inferred-fee:v1:"
CONFIRM_PREFIX = "broker-cash-inferred-fee-confirmation:v1:"
MAX_AGE = timedelta(seconds=30)
ALLOWED = frozenset({Decimal("-0.01"), Decimal("-0.02")})


def _refuse(message):
    raise cash.BrokerCashAuthorityRefused("omitted fee: " + message)


def _event_days(event):
    try:
        business = date.fromisoformat(event["details"]["system_date"])
        settlement = date.fromisoformat(str(event["settle_date"])[:10])
    except (KeyError, TypeError, ValueError):
        _refuse("missing exact native business/settlement dates")
    return business, settlement


def _event_valid(event, native_uuid):
    try:
        zero_quantity = event.get("qty") is not None and Decimal(str(event["qty"])) == 0
    except (ValueError, TypeError, ArithmeticError):
        return False
    return (isinstance(event, dict) and "net_amount" not in event
            and event.get("activity_type") == "FEE" and event.get("status") == "executed"
            and event.get("currency") == "USD" and not event.get("previous_id")
            and event.get("account_id", native_uuid) == native_uuid
            and isinstance(event.get("ref_id"), str) and bool(event["ref_id"])
            and isinstance(event.get("event_id"), str) and bool(event["event_id"])
            and zero_quantity)


class InferredFeeProof(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["paper-omitted-fee/v1"] = "paper-omitted-fee/v1"
    broker: Literal["alpaca"] = "alpaca"
    account_id: str
    native_uuid: str
    native_event: dict[str, Any]
    business_day: date
    settlement_day: date
    amount: Decimal
    plan_id: str
    plan_sha256: str
    baseline_sha256: str
    fill_cash: str
    baseline_total: Decimal
    prior_total: Decimal
    new_known_cash: Decimal
    known_batch_sha256: str
    trade_batch_sha256: str
    prior_membership: str
    prior_event_id: str
    observation_id: int
    observation_sha256: str
    book_sha256: str
    account_sha256: str
    observed_cash: Decimal
    bracket_started_at: datetime
    bracket_observed_at: datetime
    accepted_at: datetime

    @model_validator(mode="after")
    def validate_policy(self):
        if not _event_valid(self.native_event, self.native_uuid):
            raise ValueError("inference requires an executed USD omitted fee")
        if _event_days(self.native_event) != (self.business_day, self.settlement_day):
            raise ValueError("native fee dates changed")
        if self.amount not in ALLOWED or self.observation_id <= 0:
            raise ValueError("inferred fee exceeds policy or lacks observation")
        for value in (self.plan_sha256, self.baseline_sha256, self.known_batch_sha256,
                      self.prior_membership, self.book_sha256, self.account_sha256, self.observation_sha256,
                      self.trade_batch_sha256):
            if not cash._valid_digest(value):
                raise ValueError("invalid fee evidence commitment")
        clocks = (self.bracket_started_at, self.bracket_observed_at, self.accepted_at)
        if (any(value.tzinfo is None for value in clocks)
                or not clocks[0] <= clocks[1] <= clocks[2] or clocks[2] - clocks[0] > MAX_AGE):
            raise ValueError("inferred fee evidence is stale")
        expected = (Fraction(self.fill_cash) + Fraction(self.prior_total)
                    - Fraction(self.baseline_total) + Fraction(self.new_known_cash))
        if Fraction(self.observed_cash) - expected != Fraction(self.amount):
            raise ValueError("inferred fee does not explain exact account cash")
        return self


@dataclass(frozen=True)
class FeeBasis:
    account_id: str
    native_uuid: str
    plan_id: str
    plan_sha256: str
    baseline_sha256: str
    baseline_total: Decimal
    fill_cash: Fraction
    prior_membership: str
    prior_event_id: str
    observation_id: int
    observation_sha256: str
    book_sha256: str
    account_sha256: str
    observed_cash: Decimal
    started_at: datetime
    observed_at: datetime
    # GET-only final bracket confirmation; must never commit inside ingestion.
    confirm: Callable[[], Awaitable[datetime]]


def proof_hash(proof):
    return cash._digest(proof.model_dump(mode="json"))


def baseline_hash(row):
    return cash._digest({"session": str(row[0]), "state": row[1]})


def _name(broker, account_id, reference):
    return f"{PREFIX}{broker}:{account_id}:{reference}"


def _read(conn, name):
    with conn.cursor() as cur:
        cur.execute("SELECT session,state FROM sentinel_processed_sessions WHERE cursor_name=%s", (name,))
        return cur.fetchone()


def _write(conn, name, day, payload):
    with conn.cursor() as cur:
        cur.execute("INSERT INTO sentinel_processed_sessions (cursor_name,session,state)"
                    " VALUES (%s,%s,%s::jsonb) ON CONFLICT (cursor_name) DO NOTHING RETURNING 1",
                    (name, day, json.dumps(payload, sort_keys=True)))
        row = cur.fetchone()
    if row is None and _read(conn, name) != (day, payload):
        _refuse("immutable inference/confirmation changed")


def _decode(conn, name, row, *, broker, account_id):
    try:
        payload = cash._read_json_state(row[1], where=name)
        if set(payload) != {"proof", "sha256"}:
            raise ValueError("invalid inferred fee record shape")
        proof = InferredFeeProof.model_validate(payload["proof"])
        if (payload["sha256"] != proof_hash(proof) or row[0] != proof.business_day
                or (proof.broker, proof.account_id) != (broker, account_id)
                or name != _name(broker, account_id, proof.native_event["ref_id"])):
            raise ValueError("inferred fee identity or commitment changed")
        plan = journal.load_plan(conn, proof.plan_id)
        baseline = cash._plan_baseline_row(conn, proof.plan_id)
        if (plan is None or (plan.broker, plan.broker_account_id) != (broker, account_id)
                or cash._digest(journal._plan_economics(plan)) != proof.plan_sha256
                or baseline is None or baseline_hash(baseline) != proof.baseline_sha256):
            raise ValueError("inferred fee lost its immutable plan/baseline")
        observation = journal.load_observation_payload(conn, proof.observation_id)
        if cash._digest(observation) != proof.observation_sha256:
            raise ValueError("inferred fee lost its clean observation receipt")
        return proof
    except (ValueError, TypeError, KeyError, journal.ObservationEvidenceUncertifiable) as exc:
        _refuse(str(exc))


def retained(conn, *, broker, account_id):
    prefix = f"{PREFIX}{broker}:{account_id}:"
    with conn.cursor() as cur:
        cur.execute("SELECT cursor_name,session,state FROM sentinel_processed_sessions"
                    " WHERE LEFT(cursor_name,LENGTH(%s))=%s", (prefix, prefix))
        rows = cur.fetchall()
    result = {name[len(prefix):]: _decode(conn, name, (day, body), broker=broker, account_id=account_id)
              for name, day, body in rows}
    totals = {}
    for proof in result.values():
        totals[proof.business_day] = totals.get(proof.business_day, Decimal(0)) - proof.amount
    if any(value > Decimal("0.02") for value in totals.values()):
        _refuse("retained daily inference cap exceeded")
    return result


def normalize_activity(conn, *, broker, account_id, activity):
    row = _read(conn, _name(broker, account_id, activity.activity_id))
    if row is None:
        if activity.amount_inference is not None:
            _refuse("inferred fee lost its proof")
        return activity
    proof = _decode(conn, _name(broker, account_id, activity.activity_id), row,
                    broker=broker, account_id=account_id)
    digest = proof_hash(proof)
    if (activity.activity_type, activity.activity_date, activity.net_amount) != (
            "FEE", proof.settlement_day, proof.amount):
        _refuse("published fee conflicts with retained inference; correction recovery required")
    original = dict(activity.raw)
    published = original.pop("net_amount", None)
    if original != proof.native_event:
        _refuse("native inferred fee payload changed; correction recovery required")
    if activity.amount_inference not in (None, digest):
        _refuse("inference commitment changed")
    if published is not None:
        _write(conn, f"{CONFIRM_PREFIX}{broker}:{account_id}:{activity.activity_id}",
               proof.business_day, {"kind": "paper-inferred-fee-confirmation/v1",
                                    "inference": digest, "native_event": dict(activity.raw)})
    return replace(activity, amount_inference=digest)


def _trade_commitment(conn, pending, prior, basis):
    from sentinel.execution.alpaca import FinancialGradeAlpacaExecutionBroker
    from sentinel.execution.identity import DeploymentIdentity
    from sentinel.execution.fill_integrity import _posted_cash
    plan = journal.load_plan(conn, basis.plan_id)
    deployment = DeploymentIdentity(plan.deployment_id, plan.broker, plan.broker_account_id, plan.takeover_epoch)
    accepted = []
    for event in pending.trades:
        if event['event_id'] <= prior.last_event_id:
            continue
        fill = FinancialGradeAlpacaExecutionBroker._activity_execution_fill(event)
        key = journal.native_fill_key(fill.activity_id)
        rows = conn.execute('SELECT f.broker_order_id,f.client_key,f.quantity,f.price,f.filled_at FROM '
                            + journal.ACTIVE_FILLS + ' f WHERE f.fill_key=%s', (key,)).fetchall()
        commands = journal.load_commands(conn, deployment, client_keys=(fill.client_key,)) if fill.client_key else ()
        if (rows != [(fill.broker_order_id, fill.client_key, fill.quantity, fill.price, fill.filled_at)]
                or len(commands) != 1 or commands[0].broker_order_id != fill.broker_order_id
                or commands[0].instrument.broker_id != fill.asset_id or commands[0].side != fill.side
                or fill.cash_amount is None):
            _refuse('new native trade lacks exact owned fill/command cash evidence')
        cash_rows = conn.execute('SELECT state FROM sentinel_processed_sessions WHERE cursor_name IN (%s,%s)',
                                tuple(prefix + key for prefix in journal.FILL_CASH_PREFIXES)).fetchall()
        if len(cash_rows) != 1 or _posted_cash(cash_rows[0][0], order_id=fill.broker_order_id,
                client_key=fill.client_key, side=fill.side, qty=fill.quantity, price=fill.price) != fill.cash_amount:
            _refuse('new native trade cash differs from its durable posting')
        accepted.append([key, cash._digest(event)])
    return cash._digest(accepted)


async def resolve(conn, *, pending, prior, broker, account_id, basis, upper):
    batch = pending.batch
    if (broker != "alpaca" or not isinstance(batch, cash.BrokerCashActivityBatch)
            or batch.completeness is not Completeness.COMPLETE
            or batch.processed_through != upper or batch.native_account is None
            or batch.native_account[:2] != (broker, account_id)):
        _refuse("requires a complete owned PAPER activity batch")
    proofs = retained(conn, broker=broker, account_id=account_id)
    unresolved = [event for event in pending.events if event["ref_id"] not in proofs]
    if len({event["ref_id"] for event in pending.events}) != len(pending.events):
        _refuse("repeated omitted fee identity")
    if unresolved:
        if basis is None:
            raise pending
        if (not isinstance(basis, FeeBasis) or len(unresolved) != 1 or prior is None
                or (basis.account_id, basis.native_uuid) != (account_id, batch.native_account[2])
                or prior.activity_identity_scheme != cash.ACTIVITY_IDENTITY_SCHEME
                or (prior.membership_root, prior.last_event_id) != (basis.prior_membership, basis.prior_event_id)
                or batch.trade_amendments or batch.cash_revisions or batch.security_transfers):
            _refuse("ambiguous fee, baseline, account or concurrent economic revision")
        event = unresolved[0]
        if (not _event_valid(event, basis.native_uuid) or batch.last_event_id is None
                or not prior.last_event_id < event["event_id"] <= batch.last_event_id):
            _refuse("event is not an eligible omitted fee")
        business_day, settlement_day = _event_days(event)
        trade_commitment = _trade_commitment(conn, pending, prior, basis)
        ledger = cash._native_cash_ledger(conn, broker=broker, account_id=account_id)
        new_cash = Fraction(0)
        known = []
        seen = set()
        for item in batch.activities:
            item = normalize_activity(conn, broker=broker, account_id=account_id, activity=item)
            if item.activity_id in seen:
                _refuse("repeated known activity")
            seen.add(item.activity_id)
            key = cash.broker_flow_id(broker=broker, account_id=account_id, activity_id=item.activity_id)
            detail = cash._detail(item)
            commitment = cash._member_commitment(key, item.activity_date, item.net_amount, detail)
            if key in ledger:
                if ledger[key][0] != commitment:
                    _refuse("known activity conflicts with retained ledger")
            else:
                zero = _read(conn, f"broker-cash-zero:v1:{broker}:{account_id}:{item.activity_id}")
                if zero is not None and (item.net_amount != 0 or zero != (
                        item.activity_date, {"kind": "broker-cash-zero/v1", "detail": detail})):
                    _refuse("known activity conflicts with retained zero")
                new_cash += Fraction(item.net_amount)
                if item.net_amount > 0:
                    _refuse("new native credit needs independent posting confirmation")
            known.append([key, commitment, cash._digest(dict(item.raw))])
        expected = basis.fill_cash + Fraction(prior.balance_total) - Fraction(basis.baseline_total) + new_cash
        amount = exact_decimal(Fraction(basis.observed_cash) - expected)
        if amount not in ALLOWED:
            _refuse("exact unexplained debit is not one or two cents")
        used = sum((-proof.amount for proof in proofs.values() if proof.business_day == business_day), Decimal(0))
        if used - amount > Decimal("0.02"):
            _refuse("daily inferred debit exceeds two cents")
        accepted_at = await basis.confirm()
        proof = InferredFeeProof(
            account_id=account_id, native_uuid=basis.native_uuid, native_event=dict(event),
            business_day=business_day, settlement_day=settlement_day, amount=amount,
            plan_id=basis.plan_id, plan_sha256=basis.plan_sha256, baseline_sha256=basis.baseline_sha256,
            fill_cash=str(basis.fill_cash), baseline_total=basis.baseline_total,
            prior_total=prior.balance_total, new_known_cash=exact_decimal(new_cash),
            known_batch_sha256=cash._digest(known), prior_membership=basis.prior_membership,
            trade_batch_sha256=trade_commitment,
            prior_event_id=basis.prior_event_id, observation_id=basis.observation_id,
            observation_sha256=basis.observation_sha256,
            book_sha256=basis.book_sha256, account_sha256=basis.account_sha256,
            observed_cash=basis.observed_cash, bracket_started_at=basis.started_at,
            bracket_observed_at=basis.observed_at, accepted_at=accepted_at)
        _write(conn, _name(broker, account_id, event["ref_id"]), business_day,
               {"proof": proof.model_dump(mode="json"), "sha256": proof_hash(proof)})
        proofs[event["ref_id"]] = proof
    activities = list(batch.activities)
    for event in pending.events:
        proof = proofs[event["ref_id"]]
        if event != proof.native_event:
            _refuse("omitted native fee changed after inference")
        activities.append(cash.BrokerCashActivity(event["ref_id"], "FEE", proof.settlement_day,
                                                proof.amount, event, proof_hash(proof)))
    activities.sort(key=lambda item: item.raw["event_id"])
    return replace(batch, activities=tuple(activities), last_activity_id=activities[-1].activity_id)
