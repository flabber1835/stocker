"""Disarmed one-instruction sender. No network transport or deployment entry point."""
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import localcontext
from hashlib import sha256
from time import monotonic_ns
from typing import Literal
from uuid import UUID

from aegis_ira import broker, guard, guard_journal, pacing
from stocker_batch.postgres import canonical_json

from . import ledger, response


@dataclass(frozen=True, slots=True, repr=False)
class Channel:
    """A synchronous exchange, optionally restricted to one approval and method."""
    account: UUID
    exchange: Callable[[str, str, bytes | None], tuple[int, str, bytes]]
    bound: tuple[str, str] | None = None


@dataclass(frozen=True, slots=True, repr=False)
class Result:
    outcome: Literal["held", "unknown", "observed"]
    observation: broker.Observation | None = None
    held: Literal[True] = True
    trading: Literal[False] = False


def _check(ok):
    if not ok:
        raise ValueError("Sender precondition failed")


def _instruction(plan, stage, cutoff):
    _check(type(plan) is guard.Plan and type(stage) is str and stage in ("buy", "sell") and guard._utc(cutoff))
    with localcontext() as ctx:
        ctx.prec = 64
        fingerprint = guard.fingerprint(plan)
        cmd = next(guard_journal._intents(plan, fingerprint, stage), None)
        _check(cmd is not None)
        return _commitment(cmd, fingerprint, cutoff)


def _commitment(cmd, fingerprint, cutoff):
    body = broker.payload(cmd)
    identity = canonical_json(dict(
        plan=fingerprint, stage=cmd.side, request=cmd.request, account=str(cmd.account),
        opening=cmd.opening.isoformat(), asset=str(cmd.asset), body=body.decode("ascii"),
        cutoff=cutoff.astimezone(UTC).isoformat(),
    ))
    return cmd, body, sha256(b"offline-first-instruction-v1\0" + identity).hexdigest()


def seal(plan: guard.Plan, stage: str, cutoff: datetime) -> str:
    """The exercise pins this commitment independently before starting the sender."""
    return _instruction(plan, stage, cutoff)[2]


class _Time:
    def __init__(self, clock):
        self.clock = clock
        self.samples = []
        self.last = None

    def _tick(self):
        tick = monotonic_ns()
        _check(type(tick) is int and (self.last is None or tick >= self.last))
        self.last = tick
        return tick

    def read(self):
        start = self._tick()
        wall = self.clock()
        _check(guard._utc(wall) and (not self.samples or wall >= self.samples[-1][0]))
        self.samples.append((wall, start))
        return wall

    def check(self, expiry, cutoff):
        tick = self._tick()
        # Include time spent obtaining wall samples and waiting for the database.
        final = max(wall + timedelta(microseconds=(tick - t + 999) // 1000) for wall, t in self.samples)
        _check(final <= expiry and final < cutoff)


_current = ContextVar("order_exchange", default=None)


def _verified(exchange, account, approved, method):
    current = _current.get()
    return current is not None and current[0] is exchange and current[1:] == (account, approved, method)


def _channel(channel, account, approved, method):
    _check(type(channel) is Channel and type(channel.account) is UUID
           and channel.account == account and callable(channel.exchange))
    if channel.bound is not None:
        _check(type(channel.bound) is tuple and channel.bound == (approved, method))
    return channel.exchange


def _result(db, cmd, approved, reply, marked, wall, prior=None):
    _check(type(reply) is tuple and len(reply) == 3 and guard._utc(wall) and wall >= marked)

    def advance(raw):
        return response.advance(cmd, reply, marked, wall, raw, prior)

    data = ledger.record(db, cmd.account, approved, broker.client_id(cmd), marked, advance)
    return Result("observed", response.History.model_validate_json(data).seen)


def submit(db, plan: guard.Plan, evidence: guard.Evidence, channel: Channel, *,
           cutoff: datetime, clock: Callable[[], datetime]) -> Result:
    """Attempt once. An ambiguous commit is already a lookup-only outcome."""
    try:
        timer = _Time(clock)
        start = timer.read()
        _check(type(plan) is guard.Plan and type(evidence) is guard.Evidence and guard._utc(cutoff))
        plan = guard.Plan.model_validate(plan)
        e = guard.Evidence.model_validate(evidence)
        decision = guard.evaluate(plan, e, start)
        _check(decision.held and not decision.trading and decision.stage in ("buy", "sell"))
        _check(not e.sales and e.commitments == 0 and e.settled == e.cash)
        if decision.stage == "sell":
            _check(not any(line.buy for line in plan.lines))
        else:
            _check(not any(line.start for line in plan.lines))
        cmd, body, approved = _instruction(plan, decision.stage, cutoff)
        client = broker.client_id(cmd)
        exchange = _channel(channel, cmd.account, approved, "POST")
        expiry = min(e.observed, *(q.observed for q in e.inventory)) + guard.EVIDENCE_AGE
        end = min(cutoff, guard.opening_window(plan.close, plan.opening)[1])
        if decision.stage == "buy":
            end = min(end, pacing.formation_window(plan).start_before)
        marked = timer.read()
        timer.check(expiry, end)
    except Exception:
        return Result("held")

    try:
        ticket = ledger.mark(db, cmd.account, approved, client, marked_at=marked)
        with ledger.handoff(db, cmd.account, approved, client, ticket) as verify:
            timer.read()
            verify()
            timer.check(expiry, end)
            token = _current.set((exchange, cmd.account, approved, "POST"))
            try:
                reply = exchange("POST", "/v2/orders", body)
            finally:
                _current.reset(token)
        return _result(db, cmd, approved, reply, marked, timer.read())
    except Exception:
        return Result("unknown")


def lookup(db, plan: guard.Plan, stage: str, channel: Channel, *, cutoff: datetime,
           clock: Callable[[], datetime], prior: broker.Observation | None = None) -> Result:
    """Recover only the original attempt, even after a stop or a process restart."""
    try:
        cmd, _, approved = _instruction(plan, stage, cutoff)
        client = broker.client_id(cmd)
        exchange = _channel(channel, cmd.account, approved, "GET")
        marked = ledger.check_lookup(db, cmd.account, approved, client)
        token = _current.set((exchange, cmd.account, approved, "GET"))
        try:
            reply = exchange("GET", "/v2/orders:by_client_order_id?client_order_id=" + client, None)
        finally:
            _current.reset(token)
        return _result(db, cmd, approved, reply, marked, clock(), prior)
    except Exception:
        return Result("unknown")
