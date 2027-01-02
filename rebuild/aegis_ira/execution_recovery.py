"""Bounded single-binding recovery. Recompute the ledger in an empty, permanently fenced database."""

from datetime import date
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import Field, model_validator
from psycopg.types.json import Jsonb

from stocker_batch.postgres import canonical_json

from . import capital, daily_fees, execution as ex, guard_journal as journal, guard_recovery as replay
from .guard import Digest, Record, _utc, fingerprint, opening_window
from .guard_journal import _require


_LIMIT = 32 << 20


class _Confirmation(Record):
    opening: date
    stage: Literal["sell", "rotation", "buy", "idle"]
    proof: Digest


class _Archive(Record):
    version: Literal["held-roth-execution/2"] = "held-roth-execution/2"
    binding: ex.Binding
    history: replay._Image | None
    halt: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,47}$")] | None
    delivery: Annotated[tuple[ex._Delivery, ...], Field(max_length=replay._MAX_EVENTS)]
    confirmed: Annotated[tuple[_Confirmation, ...], Field(max_length=replay._MAX_EVENTS)]
    incidents: Annotated[tuple[ex.Incident, ...], Field(max_length=replay._MAX_EVENTS)]

    @model_validator(mode="after")
    def _stage_rules(self):
        prior = None
        for event in (self.history.history if self.history else ()):
            if not isinstance(event, journal.Stage):
                continue
            _require(not self.binding.compound or event.recovery is None)
            new_day = prior is not None and prior != event.plan.opening
            carried = event.statement is not None and event.statement.income is not None
            _require(carried == (new_day and self.binding.income_policy is not None))
            _require(not carried or event.quiet is None)
            prior = event.plan.opening
        return self


def _parse(data, digest):
    _require(type(data) is bytes and 0 < len(data) <= _LIMIT and type(digest) is str
             and sha256(data).hexdigest() == digest)
    image = _Archive.model_validate_json(data)
    _require(canonical_json(image.model_dump(mode="json")) == data)
    _require(image.history is None or image.history.account == image.binding.account)
    return image


def inspect(data: bytes, digest: str) -> ex.Binding:
    """Check canonical framing and the independent seal. Semantic qualification also needs restore."""
    return _parse(data, digest).binding


def _deliveries(db, binding, image, halted):
    seen = {}
    stages = {}
    required = set()
    commands_by_request = {}
    last = None
    used = set()
    daily = binding.order_protocol == daily_fees.PROTOCOL
    paired = binding.paired_daily is not None
    expected, issues = [], {}
    observed = None
    deliveries = None
    for event in (image.history if image else ()):
        if not isinstance(event, journal.Stage):
            if event.filled is not None:
                _require(not paired or _utc(event.filled))
                _require(event.request in seen)
                seen_order = seen[event.request].seen
                _require(seen_order and all(stamp <= (event.filled, 0) for stamp in seen_order.order_times()))
                _require(seen_order.first_fill_by is None or seen_order.first_fill_by <= (event.filled, 0))
            continue
        plan = event.plan
        if paired:
            _require(_utc(event.issued))
            expected.append(event)
        ex._bound(binding, plan)
        if last is None:
            _require(plan.opening == binding.first)
        elif last[0] != plan.opening:
            if binding.compound:
                _require(last[0] == plan.close and last[1] != "rotation"
                         and all(r[0] == "filled" for r in stages[last[0]][3].values()))
                previous = stages[last[0]][0]
                capital.verify_policies(binding, previous, plan)
            required.add(last)
        elif binding.compound:
            _require(last[1] == "buy" and event.evidence.sales)
            required.add((plan.opening, "rotation"))
        if last and last[0] != plan.opening and daily:
            prior = stages[last[0]]
            if paired:
                final = seen.get(prior[2][-1].request) if prior[2] else None
                daily_fees.verify_settlement(prior[0], plan, event.statement, event.evidence.observed,
                                             prior[1:], final, used, paired=True,
                                             income_enabled=binding.income_policy is not None)
            else:
                daily_fees.settle(db, binding, prior[0], plan, event.statement, event.evidence.observed,
                                  used=used)
        else:
            _require(event.statement is None)
        _require(not daily or event.quiet is None)
        if paired and last and last[0] == plan.opening:
            # No callback, write or commit intervenes. The sale and buy stages
            # share one opening, but their issue times and receipts stay distinct.
            previous, stage, commands, receipts, issued = stages[plan.opening]
            _require(previous == plan and fingerprint(previous) == fingerprint(plan))
        else:
            state, deliveries = ex._checked_opening(db, binding, plan, capture=True)
            stage, commands, receipts, issued = state
        if event.quiet is not None:
            _require(binding.compound and last and last[0] == plan.close and stage == "idle"
                     and not commands and not receipts and issued == event.issued)
            journal._verify_quiet(event, stages[last[0]][0])
            required.add((plan.opening, stage))
        last = plan.opening, stage
        stages[plan.opening] = plan, stage, commands, receipts, issued
        group = [c for c in commands if c.request in event.requests]
        _require(tuple(c.request for c in group) == event.requests)
        can_send = True
        ex._after_observation(observed, event.evidence, event.issued)
        earliest = event.issued
        _, end = opening_window(plan.close, plan.opening)
        for command in group:
            delivery = deliveries[command.request] if paired else ex._delivery(db, command)
            _require(command.request not in seen and (not delivery.attempted or can_send))
            if binding.compound or binding.order_protocol is not None:
                _require(not delivery.attempted or delivery.attempted_at is not None)
            if delivery.attempted_at is not None:
                _require(delivery.attempted and earliest <= delivery.attempted_at < end
                         and (delivery.seen_at is None) == (delivery.seen is None))
                if delivery.seen:
                    _require(delivery.seen_at >= delivery.attempted_at)
                    earliest = delivery.seen_at
                    observed = delivery.seen_at
            else:
                _require(delivery.seen_at is None)
            ex._observation(command, delivery, receipts[command], event.issued, daily=daily)
            if paired:
                issues[command.request] = event.issued
                # A daily partial is only a delivery observation. A terminal
                # result must have exactly one receipt after its own stage.
                result = receipts[command]
                if result[0] != "unknown":
                    _require(result[0] in ("filled", "rejected", "canceled"))
                    expected.append(journal._record(command.request, result))
            if daily and delivery.seen and delivery.seen.status in ("canceled", "expired") and delivery.seen.quantity:
                _require(halted and receipts[command][0] == "unknown")
            can_send = receipts[command][0] == "filled"
            seen[command.request] = delivery
            commands_by_request[command.request] = command
    _require(db.execute("""
        SELECT (SELECT count(*) FROM roth_execution.intents),
               (SELECT count(*) FROM roth_execution.delivery),
               (SELECT count(*) FROM roth_execution.openings)
    """).fetchone() == (len(seen), len(seen), len(stages)))
    if paired:
        _require(tuple(expected) == (image.history if image else ()))
        # A rotation replaces the opening's issue time only at the second claim.
        latest = {e.plan.opening: e.issued for e in expected if isinstance(e, journal.Stage)}
        _require(all(stages[day][4] == stamp for day, stamp in latest.items()))
        _require(issues == dict(db.execute("""
            SELECT request, issued FROM roth_execution.intents LIMIT %s
        """, (len(seen) + 1,)).fetchall()))
        if binding.income_policy is not None and image is not None:
            from . import income_carry
            income_carry.verify_history(binding, tuple(expected), stages, seen)
    retired = ()
    skipped = {request for request, row in seen.items() if row.retired}
    if skipped:
        plan, _, commands, receipts, _ = stages[last[0]]
        retired = ex._suffix(db, plan, commands, receipts, recorded=True)
        _require(skipped == {c.request for c in retired})
        required.add(last)
    proofs = []
    for day, phase, proof in db.execute("""
        SELECT opening,stage,proof FROM roth_execution.confirmed ORDER BY opening,stage
    """).fetchall():
        _require(day in stages)
        plan, stage, _, receipts, issued = stages[day]
        if phase == "rotation" and stage == "buy":
            receipts = {c: r for c, r in receipts.items() if c.side == "sell"}
            _require(receipts)
        else:
            _require(phase == stage)
        suffix = retired if (day, phase) == last else ()
        actual = {c: result for c, result in receipts.items() if c not in suffix}
        cash, positions, _, _ = journal._inventory(plan, actual, issued)
        _require(proof == ex._proof(plan, phase, cash, positions, suffix))
        proofs.append(_Confirmation(opening=day, stage=phase, proof=proof))
        required.discard((day, phase))
    _require(not required)
    incidents = []
    for request, body in db.execute("""
        SELECT request,body::text FROM roth_execution.incidents ORDER BY sequence LIMIT %s
    """, (replay._MAX_EVENTS + 1,)).fetchall():
        event = ex.Incident.model_validate_json(body)
        _require(halted and event.request == request and request in seen and request not in skipped)
        delivery = seen[request]
        if event.previous:
            _require(delivery.seen and ex._consistent(event.previous, delivery.seen))
            event.previous.receipt(commands_by_request[request])
        if event.reason == "invalid_order":
            _require(event.raw_sha256 is not None and event.incoming is None)
        else:
            _require(event.incoming is not None and event.raw_sha256 is None)
            event.incoming.receipt(commands_by_request[request])
            if event.reason == "unexpected_order":
                _require(not delivery.attempted and event.previous is None)
            else:
                _require(delivery.attempted)
        incidents.append(event)
    by_reason = {i.reason for i in incidents}
    if halted in ("invalid_order", "conflict", "invalid_fill", "unexpected_order"):
        _require(halted in by_reason)
    return tuple(seen[k] for k in sorted(seen)), tuple(proofs), tuple(incidents)


def _build(db, binding, *, before_fills=()) -> tuple[_Archive, bytes]:
    """Build once under the lock. Only stage comparison may project the state digest."""
    history = None
    if db.execute("SELECT 1 FROM roth_execution.history LIMIT 1").fetchone():
        history, _ = replay._build(db, binding.account, before_fills=before_fills)
        _require(not history.conflicts)
    halt = db.execute("SELECT halt FROM roth_execution.gate").fetchone()[0]
    delivery, confirmed, incidents = _deliveries(db, binding, history, halt)
    image = _Archive(binding=binding, history=history, halt=halt, delivery=delivery, confirmed=confirmed,
                     incidents=incidents)
    data = canonical_json(image.model_dump(mode="json"))
    _require(len(data) <= _LIMIT)
    return image, data


def _capture(db, binding):
    return _build(db, binding)[1]


def capture(db, binding):
    with ex._locked(db, binding, readonly=True) as ledger:
        return _capture(ledger, binding)


def restore(db, binding, data, digest):
    image = _parse(data, digest)
    _require(image.binding == binding)
    with ex._locked(db, binding) as ledger:
        _require(not ledger.execute("""
            SELECT 1 FROM roth_execution.gate WHERE halt IS NOT NULL
            UNION ALL SELECT 1 FROM roth_execution.history
            UNION ALL SELECT 1 FROM roth_execution.openings
        """).fetchone())
        if image.history:
            source = canonical_json(image.history.model_dump(mode="json"))
            replay._restore_locked(ledger, binding.account, image.history, source, digest, compound=binding.compound,
                                   daily=binding.order_protocol == daily_fees.PROTOCOL,
                                   income_enabled=binding.income_policy is not None)
        else:
            ledger.execute("INSERT INTO roth_execution.fence VALUES (%s,%s)", (binding.account, digest))
        for row in image.delivery:
            _require(not row.retired or not row.attempted and not row.cancel and row.seen is None)
            ledger.execute("""
                INSERT INTO roth_execution.delivery
                (request,client,attempted,retired,cancel,broker,seen,attempted_at,seen_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (row.request, row.client, row.attempted, row.retired, row.cancel,
                           row.seen.broker if row.seen else None, Jsonb(row.seen.model_dump(mode="json")) if row.seen else None,
                           row.attempted_at, row.seen_at))
        for row in image.confirmed:
            ledger.execute("INSERT INTO roth_execution.confirmed VALUES (%s,%s,%s,%s)",
                           (binding.account, row.opening, row.stage, row.proof))
        for event in image.incidents:
            ledger.execute("INSERT INTO roth_execution.incidents(request,body) VALUES (%s,%s)",
                           (event.request, Jsonb(event.model_dump(mode="json"))))
        if image.halt:
            ex._stop(ledger, image.halt)
        _require(_capture(ledger, binding) == data)
    return {"restored": True, "held": True, "trading": False}
