"""Replay a hypothetical owner agreement. No broker, persistence or trading authority."""
from datetime import datetime, timedelta
from decimal import localcontext
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from stocker_batch.postgres import canonical_json

from . import guard


class Scope(guard.Record):
    account: UUID
    mandate: guard.Digest
    epoch: UUID
    opening_plan: guard.Digest


class Confirmation(guard.Record):
    scope: Scope
    purpose: Literal["start", "resume"]
    at: datetime
    settled: guard.Money
    exclusive_control: bool
    no_automatic_transfers: bool
    no_pending_transfers: bool
    wait_for_suspension: bool
    approved: bool


class Activity(guard.Record):
    key: str = Field(pattern=r"^[!-~]{1,160}$")
    at: datetime
    kind: Literal["BUY", "SELL", "DIV", "FEE", "CSD", "CSW"]
    amount: guard.Money


Entries = Annotated[tuple[Activity, ...], Field(max_length=100)]


class Facts(guard.Record):
    scope: Scope
    since: datetime
    cash: guard.Money
    power: guard.Money
    settled: guard.Money
    commitments: guard.Money
    pending_in: guard.Money | None
    pending_out: guard.Money | None
    transfer_planned: bool
    orders_resolved: bool
    no_positions: bool
    activities: Entries


class Read(guard.Record):
    at: datetime
    facts: Facts


class Step(guard.Record):
    sequence: int
    previous: guard.Digest | None
    phase: Literal["start", "observe", "suspend", "transfer", "resume", "stop"]
    first: Read
    second: Read
    ledger: Entries
    owner: Confirmation | None = None
    initiated: datetime | None = None


class Result(guard.Record):
    finding: Literal["explicit_zero", "agreement", "suspended", "reconciled", "stopped"]
    held: Literal[True] = True
    trading: Literal[False] = False


def digest(step: Step) -> str:
    data = Step.model_validate(step).model_dump(mode="json")
    return sha256(b"roth-suspension-study/1\0" + canonical_json(data)).hexdigest()


def _require(ok):
    if not ok:
        raise ValueError


def _pair(step, last):
    a, b = step.first, step.second
    for read in (a, b):
        _require(guard._utc(read.at) and guard._utc(read.facts.since)
                 and all(guard._utc(row.at) for row in read.facts.activities))
    facts = a.facts
    _require(facts == b.facts and facts.activities == step.ledger and facts.orders_resolved
             and not facts.transfer_planned and facts.commitments == 0
             and facts.cash == facts.power == facts.settled
             and facts.since < a.at < b.at <= a.at + guard.EVIDENCE_AGE
             and (last is None or facts.since == last))
    _require(facts.pending_in == facts.pending_out == 0 or facts.pending_in is facts.pending_out is None)
    return facts


def _owner(step, facts, checked):
    owner = step.owner
    _require(owner and owner.purpose == step.phase and owner.scope == facts.scope
             and owner.exclusive_control and owner.no_automatic_transfers and owner.no_pending_transfers
             and owner.wait_for_suspension and owner.approved and owner.settled == facts.cash > 0
             and guard._utc(owner.at) and facts.since < owner.at <= step.first.at
             and checked - owner.at < timedelta(minutes=5))


def _replay(origin, history, expected, now):
    scope = Scope.model_validate(origin)
    _require(type(history) is tuple and 0 < len(history) <= 512 and guard._utc(now)
             and type(expected) is str and scope.account.int and int(scope.mandate, 16))
    epochs, seen = set(), set()
    previous = last = None
    state = "initial"
    cash = guard.ZERO
    for sequence, raw in enumerate(history, 1):
        step = Step.model_validate(raw)
        _require(step.sequence == sequence and step.previous == previous)
        facts = _pair(step, last)
        phase = step.phase
        if phase == "resume":
            _require(state == "reconciled" and scope.account == facts.scope.account
                     and scope.mandate == facts.scope.mandate)
            scope = facts.scope
        _require(facts.scope == scope)
        if phase in ("start", "resume"):
            _require(scope.epoch.int and scope.epoch not in epochs and int(scope.opening_plan, 16))
            epochs.add(scope.epoch)
            _owner(step, facts, now if sequence == len(history) else step.second.at)
            if phase == "start":
                _require(state == "initial" and facts.no_positions)
                cash = facts.cash
            state = "observing"
        else:
            _require(step.owner is None)
            if phase == "transfer":
                _require(state == "suspended" and len(step.ledger) == 1 and guard._utc(step.initiated)
                         and last < step.initiated < step.ledger[0].at)
                state = "reconciled"
            else:
                _require(state == "observing" and phase in ("observe", "suspend"))
                if phase == "suspend":
                    state = "suspended"
        _require((step.initiated is not None) == (phase == "transfer"))
        stamp = facts.since
        for row in step.ledger:
            _require(phase in ("observe", "transfer") and row.key not in seen and row.amount > 0
                     and guard._utc(row.at) and stamp < row.at <= step.first.at
                     and (row.kind in ("CSD", "CSW")) == (phase == "transfer"))
            seen.add(row.key)
            stamp = row.at
            cash += row.amount if row.kind in ("SELL", "DIV", "CSD") else -row.amount
            _require(cash >= 0)
        _require(cash == facts.cash)
        previous, last = digest(step), step.second.at
    _require(previous == expected and last <= now <= step.first.at + guard.EVIDENCE_AGE)
    if state == "observing":
        return "agreement" if facts.pending_in is None else "explicit_zero"
    return state


def compare(origin: Scope, history: tuple[Step, ...], *, expected: str, now: datetime) -> Result:
    """Classify a wholly synthetic trace against its independently supplied latest reference."""
    try:
        with localcontext() as ctx:
            ctx.prec = 64
            return Result(finding=_replay(origin, history, expected, now))
    except Exception:
        return Result(finding="stopped")
