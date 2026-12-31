"""Advance a disarmed stage one durable delivery at a time, on a disposable database only."""
from datetime import datetime
from typing import Callable

from . import broker, execution as ex, guard, guard_journal as journal
from .guard_journal import _require


def begin(db, binding: ex.Binding, plan: guard.Plan, evidence: guard.Evidence, now: datetime,
          *, recovery: journal.Recovery | None = None, eligible: bool = False):
    """Commit UNKNOWN identities separately from sending. Never reissue a committed claim."""
    with ex._writer(db, binding) as owned, ex._locked(db, binding, fixture=True, sending=True) as ledger:
        _require(owned)
        row = ledger.execute("SELECT stage FROM roth_execution.openings WHERE account=%s AND opening=%s",
                             (binding.account, plan.opening)).fetchone()
        if row == ("rotation",):
            # The independent inventory confirmation must precede the purchase claim.
            latest = ex._previous(ledger, binding)
            _require(latest == plan and ex._opening(ledger, binding, plan)[0] == "rotation")
            if (not evidence.sales or (plan.reuse_posted and eligible is not True)
                    or guard.evaluate(plan, evidence, now).stage != "buy"):
                ex._stop(ledger, "proceeds_review")
                return None
        return ex._claim(ledger, binding, plan, evidence, now, recovery)


def _current(ledger, binding, plan):
    _, commands, receipts, issued = ex._opening(ledger, binding, plan)
    raw, = ledger.execute("""
        SELECT event::text FROM roth_execution.history
        WHERE event->>'kind'='stage' ORDER BY sequence DESC LIMIT 1
    """).fetchone()
    event = journal.Stage.model_validate_json(raw)
    _require(event.plan == plan and event.issued == issued)
    side = guard.evaluate(plan, event.evidence, event.issued).stage
    _require(side in ("buy", "sell", "idle"))
    group = tuple(c for c in commands if c.request in event.requests)
    _require(tuple(c.request for c in group) == event.requests
             and group == tuple(journal._intents(plan, guard.fingerprint(plan), side)))
    prefix = {}
    ready = []
    earliest = issued
    for command in commands:
        delivery = ex._delivery(ledger, command)
        result = receipts[command]
        if result[0] == "filled":
            _require(not ready and delivery.attempted and delivery.seen and delivery.seen.status == "filled")
            receipt = delivery.seen.receipt(command)
            _require(receipt is not None and delivery.attempted_at and delivery.seen_at)
            original = journal._original(ledger, command)[1]
            _require(result == journal._receipt(command, original, receipt.outcome, receipt.broker,
                                               receipt.quantity, receipt.gross, receipt.fee, receipt.filled, None))
            _require(delivery.attempted_at <= receipt.filled <= delivery.seen_at)
            if command in group:
                _require(delivery.attempted_at >= earliest)
                earliest = delivery.seen_at
            else:
                _require(delivery.seen_at <= issued)
            prefix[command] = result
        else:
            _require(command in group)
            if not delivery.attempted:
                _require(not delivery.retired and not delivery.cancel and delivery.seen is None
                         and result == ("unknown", None, None, None, None, None))
            if ready:
                _require(not delivery.attempted and result[0] == "unknown")
            ready.append(command)
    return event, prefix, tuple(ready), earliest


def _check(event, filled, remaining, reading, now):
    """Match the rolling broker state to the immutable plan plus exact cumulative receipts."""
    plan = event.plan
    e = guard.Evidence.model_validate(reading)
    guard._preflight(plan, e)
    guard._window(plan, e, now)
    _require(e.commitments == event.evidence.commitments)
    cash, holdings, latest, complete = journal._inventory(plan, filled, event.issued)
    _require(complete and e.observed >= latest and e.cash == cash
             and e.power == plan.power + cash - plan.cash)
    positions = {(q.asset, q.symbol): q.position for q in e.inventory}
    _require(len(positions) == len(e.inventory) == len(plan.lines)
             and all(latest <= q.observed <= e.observed and q.eligible_fractional_us_equity for q in e.inventory))
    for line in plan.lines:
        key = line.asset, line.symbol
        _require(positions.get(key) == holdings.get(key, 0))

    sales = {c.asset: result[1:] for c, result in filled.items() if c.side == "sell"}
    _require(len(e.sales) == len(sales) and sales == {
        s.asset: (s.broker, s.quantity, s.gross, s.fee, s.filled) for s in e.sales
    })
    spent = sum((result[3] for c, result in filled.items() if c.side == "buy"), guard.ZERO)
    _require(max(guard.ZERO, plan.settled - spent) <= e.settled <= min(plan.settled, cash))
    if remaining and remaining[0].side == "buy":
        # A posting can already be included in cash. It only expands the eligible portion.
        net = sum((gross - fee for _, _, gross, fee, _ in sales.values()), guard.ZERO)
        usable = plan.settled + (net if plan.reuse_posted else guard.ZERO) - spent
        capacity = min(cash, e.power, usable) - e.commitments
        budgets = {line.symbol: line.buy for line in plan.lines if line.buy}
        rest = {c.symbol: budgets[c.symbol] for c in remaining}
        slots = {key: i for i, key in enumerate(k for k in rest if k != guard.BILL)}
        guard.funded_group(rest, slots, cash=cash, power=e.power, capacity=capacity)
    return cash, holdings


def _validate(ledger, event, filled, remaining, reading, now):
    try:
        return _check(event, filled, remaining, reading, now)
    except (guard._Hold, ValueError, ArithmeticError, TypeError, KeyError):
        ex._stop(ledger, "stage_evidence")
        return None


def _observe(ledger, command, peer, method, clock):
    """Distinguish a normal intermediate status from an unconfirmed exchange."""
    try:
        observation = peer._read(command, method)
    except broker.Malformed as exc:
        return ex._incident(ledger, ex._delivery(ledger, command), "invalid_order", raw=exc.digest)
    except ValueError:
        observation = None
    if observation is None:
        ex._stop(ledger, "lost_receipt")
        return "unknown"
    received = clock()
    _require(guard._utc(received))
    result = ex._record(ledger, command, observation, received=received)
    if result in ("canceled", "rejected"):
        ex._stop(ledger, result)
    if result == "unknown" and not observation.terminal:
        return "pending"
    return result


def step(db, binding: ex.Binding, plan: guard.Plan, peer, read: Callable[[], guard.Evidence],
         clock: Callable[[], datetime], *, eligible: Callable[[], bool] | None = None) -> str:
    """Poll one attempted order, attempt one untouched order or verify final inventory."""
    ex._check_adapter(binding, peer)
    with ex._writer(db, binding) as owned:
        if not owned:
            return "busy"
        try:
            return _advance(db, binding, plan, peer, read, clock, eligible)
        except (ValueError, TypeError, ArithmeticError, KeyError):
            # The original transaction rolled back. Preserve the stop separately.
            with ex._locked(db, binding, fixture=True) as ledger:
                ex._stop(ledger, "stage_integrity")
            raise


def _advance(db, binding, plan, peer, read, clock, eligible):
    with ex._locked(db, binding, fixture=True, probe=True) as ledger:
        state = _current(ledger, binding, plan)
        event, prefix, remaining, earliest = state
        command = remaining[0] if remaining else None
        if command and ex._delivery(ledger, command).attempted:
            ex._gate(db, binding)
            if ex._delivery(ledger, command).seen is None:
                ex._stop(ledger, "lost_receipt")
            if journal._original(ledger, command)[0][0] in ("rejected", "canceled"):
                ex._stop(ledger, "incomplete")
                return "held"
            return _observe(ledger, command, peer, "GET", clock)
        if db.execute("SELECT halt FROM roth_execution.gate").fetchone()[0] is not None:
            return "held"
        if not command:
            stage = ex._opening(ledger, binding, plan)[0]
            if ledger.execute("""SELECT 1 FROM roth_execution.confirmed
                                 WHERE account=%s AND opening=%s AND stage=%s""",
                              (plan.account, plan.opening, stage)).fetchone():
                _require(ex._previous(ledger, binding) == plan)
                return "confirmed"
        if command:
            try:
                existing = peer._read(command, "GET")
            except broker.Malformed as exc:
                ex._gate(db, binding)
                return ex._incident(ledger, ex._delivery(ledger, command), "invalid_order", raw=exc.digest)
            except ValueError:
                return "unavailable"
            if existing is not None:
                ex._gate(db, binding)
                return ex._incident(ledger, ex._delivery(ledger, command), "unexpected_order", incoming=existing)
        needs_permission = command and command.side == "buy" and event.evidence.sales and plan.reuse_posted
        try:
            reading = guard.Evidence.model_validate(read())
            permitted = not needs_permission or eligible is not None and eligible() is True
        except Exception:
            ex._stop(ledger, "proceeds_review" if needs_permission else "stage_evidence")
            return "held"
        if ex._gate(db, binding) is not None:
            return "held"
        if not permitted:
            ex._stop(ledger, "proceeds_review")
            return "held"
        _require(_current(ledger, binding, plan) == state)
        attempted = clock()
        result = _validate(ledger, event, prefix, remaining, reading, attempted)
        if result is None:
            return "held"
        if any(q.observed < earliest for q in reading.inventory):
            ex._stop(ledger, "stage_evidence")
            return "held"
        if not command:
            ex._confirm(ledger, plan, stage, *result, ())
            return "confirmed"
        _require(ledger.execute("""
            UPDATE roth_execution.delivery SET attempted=true,attempted_at=%s
            WHERE request=%s AND NOT attempted AND NOT retired
        """, (attempted, command.request)).rowcount == 1)

    # Separate commit boundary. A crash on either side of a POST can only lead to lookup.
    with ex._locked(db, binding, fixture=True) as ledger:
        if ex._gate(db, binding) is not None:
            return "held"
        row = ex._delivery(ledger, command)
        _require(row.attempted and row.seen is None and not row.cancel)
        _require(row.attempted_at == attempted and _current(ledger, binding, plan) == state)
        stamp = clock()
        if _validate(ledger, event, prefix, remaining, reading, stamp) is None or stamp < attempted:
            ex._stop(ledger, "stage_evidence")
            return "held"
        return _observe(ledger, command, peer, "POST", clock)
