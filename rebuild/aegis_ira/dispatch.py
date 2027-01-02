"""Advance a disarmed stage one durable delivery at a time, on a disposable database only."""
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Lock, get_ident
from time import monotonic_ns
from typing import Callable
from uuid import UUID

from . import broker, capacity, daily_fees, daily_statement, execution as ex, guard, guard_journal as journal, pacing
from . import checkpoint, daily_pair
from .guard_journal import _require


class Permission(guard.Record):
    account: UUID
    mandate: guard.Digest
    plan_hash: guard.Digest
    observed: datetime
    allowed: bool


def _rotation(plan):
    return any(line.sell for line in plan.lines) and any(line.buy for line in plan.lines)


def _purchase_window(binding, plan, side):
    if plan.opening == binding.first:
        return pacing.formation_window(plan), "formation_capacity"
    if side == "buy" and _rotation(plan):
        return pacing.replacement_window(plan), "rotation_capacity"
    return None, None


def _permission(check):
    try:
        return check() if check is not None else None
    except Exception:
        return None


def _permitted(binding, plan, earliest, now, value):
    if type(value) is not Permission:
        return False
    try:
        p = Permission.model_validate(value)
        return (p.allowed and p.account == binding.account == plan.account and p.mandate == binding.mandate
                and p.plan_hash == guard.fingerprint(plan) and guard._utc(p.observed) and guard._utc(now)
                and earliest <= p.observed <= now and now - p.observed <= guard.EVIDENCE_AGE)
    except (ValueError, TypeError, ArithmeticError):
        return False


def _sale_hold(binding, plan, evidence, now, eligible, *, sale_cutoff=None):
    """Identify a funding or capacity stop before the first sale of a rotation."""
    if not _rotation(plan):
        return None
    ex._bound(binding, plan)
    try:
        guard._window(plan, evidence, now)
    except guard._Hold:
        raise ValueError("Outside fresh rotation window") from None
    decision = guard.evaluate(plan, evidence, now)
    if decision.reason in ("funding", "funds", "capital", "minimum", "posting") or (
            decision.stage == "sell" and plan.reuse_posted
            and not _permitted(binding, plan, evidence.observed, now, eligible)):
        return "proceeds_review"
    _require(decision.stage == "sell")
    limit = sale_cutoff if sale_cutoff is not None else pacing.rotation_cutoff(plan, paired=binding.paired_daily is not None)
    return "rotation_capacity" if now >= limit else None


def begin(db, binding: ex.Binding, plan: guard.Plan, evidence: guard.Evidence, now: datetime,
          *, recovery: journal.Recovery | None = None, eligible: Permission | None = None):
    """Claim formation, a same-day replacement or a fixed-cap exercise. Never send here."""
    with ex._writer(db, binding) as owned, ex._locked(db, binding, fixture=True, sending=True) as ledger:
        _require(owned)
        if binding.compound:
            plan = guard.Plan.model_validate(plan)
            evidence = guard.Evidence.model_validate(evidence)
            _require(recovery is None)
        row = ledger.execute("SELECT stage FROM roth_execution.openings WHERE account=%s AND opening=%s",
                             (binding.account, plan.opening)).fetchone()
        _require(row or not binding.compound or plan.opening == binding.first)
        if binding.compound and evidence.pending_transfer:
            daily_pair.check_transfer(binding, plan, evidence, now)
            _require(not ledger.execute("SELECT 1 FROM roth_execution.openings WHERE opening>%s LIMIT 1",
                                        (plan.opening,)).fetchone())
            if row:
                _, _, _, issued = ex._opening(ledger, binding, plan)
                ex._after_observation(issued, evidence, now)
                ex._after_delivery(ledger, plan.opening, evidence, now)
            ex._stop(ledger, "transfer_review")
            return None
        if row is None:
            if binding.paired_daily is not None and plan.opening == binding.first:
                ex._bound(binding, plan)
                _require(guard.evaluate(plan, evidence, now).stage == "buy")
                if now >= pacing.formation_window(plan).claim_before:
                    ex._stop(ledger, "formation_capacity")
                    return None
            reason = _sale_hold(binding, plan, evidence, now, eligible)
            if reason:
                ex._stop(ledger, reason)
                return None
        if row == ("rotation",):
            # The independent inventory confirmation must precede the purchase claim.
            latest = ex._previous(ledger, binding)
            _require(latest == plan)
            phase, _, receipts, _ = ex._opening(ledger, binding, plan)
            _require(phase == "rotation")
            if (not evidence.sales
                    or (binding.paired_daily is not None and not journal._sales_match(evidence, receipts))
                    or (plan.reuse_posted and not _permitted(binding, plan, evidence.observed, now, eligible))
                    or guard.evaluate(plan, evidence, now).stage != "buy"):
                ex._stop(ledger, "proceeds_review")
                return None
            if binding.paired_daily is not None and now >= pacing.replacement_window(plan).claim_before:
                ex._stop(ledger, "rotation_capacity")
                return None
        return ex._claim(ledger, binding, plan, evidence, now, recovery)


def _admission_time(started, earliest, end, cutoff):
    # The caller's clock cannot account for work after its own final sample.
    elapsed = monotonic_ns() - started
    _require(elapsed >= 0)
    final = max(end, earliest + timedelta(microseconds=(elapsed + 999) // 1000))
    _require(final <= earliest + guard.EVIDENCE_AGE and final < cutoff)
    return final


def begin_next(db, binding: ex.Binding, plan: guard.Plan, read: Callable[[], guard.Evidence],
               clock: Callable[[], datetime], *, checkpoint_source, eligible: Callable[[], Permission] | None = None,
               statement: daily_statement.Statement | None = None, posted=None):
    """First claim of a later compound session. No proof survives the writer transaction."""
    from . import recheck, reentry

    plan = guard.Plan.model_validate(plan)
    _require(binding.compound and callable(read) and callable(clock))
    with ex._writer(db, binding) as owned, ex._locked(db, binding, fixture=True, sending=True, probe=True) as ledger:
        _require(owned)
        before = recheck.snapshot(ledger)
        images = ((ledger, before),)
        anchor, archive = ex._predecessor(ledger, binding, plan, checkpoint_source)
        if binding.income_policy:
            from . import income_carry
            try:
                statement = income_carry.prepare(ledger, binding, checkpoint_source, anchor, archive, statement, posted)
            except (daily_pair.TransferReview, daily_pair.TransferUnknown) as stop:
                reentry._unchanged(checkpoint_source, anchor, archive, images)
                ex._stop(ledger, "transfer_review" if isinstance(stop, daily_pair.TransferReview) else "transfer_unknown")
                return None
        else:
            _require(posted is None)
        reentry._unchanged(checkpoint_source, anchor, archive, images)
        start, cutoff = guard.opening_window(plan.close, plan.opening)
        sale_cutoff = (pacing.rotation_cutoff(plan, paired=binding.paired_daily is not None)
                       if _rotation(plan) else None)
        started = monotonic_ns()
        earliest = _time(clock)
        _require(earliest is not None and start <= earliest < cutoff)
        if binding.income_policy:
            _require(statement.income.received <= earliest)
        evidence = guard.Evidence.model_validate(read())
        received = _time(clock)
        _require(received is not None and earliest <= received <= earliest + guard.EVIDENCE_AGE)
        _require(guard._utc(evidence.observed) and all(guard._utc(p.observed) for p in evidence.inventory))
        ex._after_observation(earliest, evidence, received)
        permission = (_permission(eligible) if sale_cutoff is not None and plan.reuse_posted
                      and not evidence.pending_transfer else None)

        # Leave a manual stop available while the reader runs. Serialize the commit with it.
        _require(ex._gate(db, binding) is None)
        reentry._unchanged(checkpoint_source, anchor, archive, images)
        issued = _time(clock)
        _require(issued is not None and received <= issued <= earliest + guard.EVIDENCE_AGE and issued < cutoff)
        ex._after_delivery(ledger, plan.close, evidence, issued)
        if evidence.pending_transfer:
            daily_pair.check_transfer(binding, plan, evidence, issued)
            reentry._unchanged(checkpoint_source, anchor, archive, images)
            _admission_time(started, earliest, issued, cutoff)
            ex._stop(ledger, "transfer_review")
            return None
        reason = _sale_hold(binding, plan, evidence, issued, permission, sale_cutoff=sale_cutoff)
        if reason:
            ex._stop(ledger, reason)
            return None

        if binding.order_protocol == daily_fees.PROTOCOL:
            prior = ex._previous(ledger, binding)
            _require(prior and prior.opening == plan.close and type(statement) is daily_statement.Statement)
            statement = daily_statement.Statement.model_validate(statement)
            daily_fees.settle(ledger, binding, prior, plan, statement, evidence.observed)
        else:
            _require(statement is None)
        group = ex._record_stage(ledger, binding, plan, evidence, issued, None, statement=statement)
        provisional = recheck.after_claim(ledger, before, len(group))
        end = _time(clock)
        _require(end is not None and issued <= end)
        reentry._unchanged(checkpoint_source, anchor, archive, ((ledger, provisional),))
        final = _admission_time(started, earliest, end, cutoff)
        if sale_cutoff is not None:
            _require(final < sale_cutoff)
            if plan.reuse_posted:
                _require(_permitted(binding, plan, evidence.observed, final, permission))
        return group


def _current(ledger, binding, plan):
    _, commands, receipts, issued = ex._opening(ledger, binding, plan)
    raw, = ledger.execute("""
        SELECT event::text FROM roth_execution.history
        WHERE event->>'kind'='stage' ORDER BY sequence DESC LIMIT 1
    """).fetchone()
    event = journal.Stage.model_validate_json(raw)
    _require(event.plan == plan and event.issued == issued)
    if event.quiet is not None:
        _require(ex._previous(ledger, binding) == plan and binding.compound and not commands)
        side = "idle"
    else:
        side = guard.evaluate(plan, event.evidence, event.issued).stage
    _require(side in ("buy", "sell", "idle"))
    group = tuple(c for c in commands if c.request in event.requests)
    _require(tuple(c.request for c in group) == event.requests
             and group == tuple(journal._intents(plan, guard.fingerprint(plan), side, sales=event.evidence.sales)))
    prefix = {}
    ready = []
    earliest = issued
    for command in commands:
        delivery = ex._delivery(ledger, command)
        result = receipts[command]
        if result[0] in ("partial", "filled"):
            original = ledger.original(command)[1]
            ex._observation(command, delivery, result, original, daily=binding.order_protocol == daily_fees.PROTOCOL)
        if result[0] == "filled":
            _require(not ready and delivery.attempted and delivery.seen and delivery.seen.status == "filled")
            _require(delivery.attempted_at and delivery.seen_at)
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
    spent = sum((result[3] + result[4] for c, result in filled.items() if c.side == "buy"), guard.ZERO)
    _require(max(guard.ZERO, plan.settled - spent) <= e.settled <= min(plan.settled, cash))
    net = sum((gross - fee for _, _, gross, fee, _ in sales.values()), guard.ZERO)
    if remaining and remaining[0].side == "sell" and _rotation(plan):
        marked = {True: guard.ZERO, False: guard.ZERO}
        for line in plan.lines:
            marked[line.symbol != guard.BILL] += (line.start - line.sell) * line.raw_close
        buys = {line.symbol: line.buy for line in plan.lines if line.buy}
        guard.check_sales(plan, e, buys, marked, net, sales)
    elif remaining and remaining[0].side == "buy":
        # A posting can already be included in cash. It only expands the eligible portion.
        usable = plan.settled + (net if plan.reuse_posted else guard.ZERO) - spent
        capacity = min(cash, e.power, usable) - e.commitments
        budgets = guard.purchase_budgets(plan, net)
        rest = {c.symbol: budgets[c.symbol] for c in remaining}
        slots = {key: i for i, key in enumerate(k for k in rest if k != guard.BILL)}
        guard.funded_group(rest, slots, cash=cash, power=e.power, capacity=capacity)
    return cash, holdings


def _validate(ledger, event, filled, remaining, reading, now):
    try:
        return _check(event, filled, remaining, reading, now)
    except guard._Hold as exc:
        funding = exc.args[0] in ("capital", "minimum", "funding", "funds") and _rotation(event.plan)
        ex._stop(ledger, "proceeds_review" if funding else "stage_evidence")
        return None
    except (ValueError, ArithmeticError, TypeError, KeyError):
        ex._stop(ledger, "stage_evidence")
        return None


def _time(clock):
    try:
        stamp = clock()
        return stamp if guard._utc(stamp) else None
    except Exception:
        return None


class _PairedClock:
    """Keep raw timestamps for the journal and a conservative age for vetoes."""

    def __init__(self, clock):
        self.clock = clock
        self.samples = []
        self.last = None

    def _tick(self):
        tick = monotonic_ns()
        if self.last is not None and tick < self.last:
            raise guard._Hold("stale")
        self.last = tick
        return tick

    def __call__(self):
        tick = self._tick()
        wall = self.clock()
        if not guard._utc(wall) or (self.samples and wall < self.samples[-1][0]):
            raise guard._Hold("stale")
        self.samples.append((wall, tick))
        return wall

    def bound(self):
        # At most five samples. Use the latest implied time, so overlapping
        # advances of the two clocks never consume the same interval twice.
        try:
            tick = self._tick()
            return max(wall + timedelta(microseconds=(tick - anchor + 999) // 1000)
                       for wall, anchor in self.samples)
        except (guard._Hold, OverflowError):
            return None


def _send_proof(ledger, transaction, binding, command, attempted):
    # A callback can outlive the connection and its gate lock. Never reconnect to finish a send.
    rows = ledger.execute("""
        SELECT g.binding::text, g.halt
        FROM roth_execution.gate g CROSS JOIN roth_execution.delivery d
        WHERE pg_current_xact_id_if_assigned()::text = %s
          AND NOT g.armed AND NOT EXISTS (SELECT 1 FROM roth_execution.fence)
          AND d.request = %s AND d.client = %s AND d.attempted AND d.attempted_at = %s
          AND NOT d.retired AND NOT d.cancel AND d.seen IS NULL AND d.seen_at IS NULL
    """, (transaction, command.request, broker.client_id(command), attempted)).fetchall()
    if len(rows) != 1 or ex.Binding.model_validate_json(rows[0][0]) != binding:
        raise RuntimeError("Roth send transaction no longer verified")
    if rows[0][1] is not None:
        raise guard._Hold("stopped")


@dataclass(frozen=True)
class _Capacity:
    before: datetime
    reason: str

    def expired(self, ledger, stamp):
        if stamp < self.before:
            return False
        ex._stop(ledger, self.reason)
        return True


class _Handoff:
    """Check the simulated send after encoding and keep the actual attempt time."""

    def __init__(self, plan, reading, attempted, stamp, clock, send_before, limit, *, proof, compound, command):
        self.command = command
        _, end = guard.opening_window(plan.close, plan.opening)
        oldest = min((reading.observed, *(q.observed for q in reading.inventory)))
        # Any required permission postdates this inventory and cannot extend its life.
        self.deadline = oldest + guard.EVIDENCE_AGE
        self.end = end if send_before is None else min(end, send_before)
        self.limit = limit
        self.attempted = attempted
        self.stamp = stamp
        self.clock = clock
        self.proof = proof
        self.compound = compound
        self.sent = None

    def __call__(self):
        paired = type(self.clock) is _PairedClock
        started = monotonic_ns() if self.compound and not paired else None
        now = _time(self.clock)
        try:
            self.proof()
        except ValueError:
            # Invalid proof data must not look like a lost response from the peer.
            raise RuntimeError("Roth send transaction no longer verified") from None
        elapsed = monotonic_ns() - started if started is not None else 0
        if now is None or not self.stamp <= now < self.end or elapsed < 0:
            raise guard._Hold("stale")
        final = self.clock.bound() if paired else now + timedelta(microseconds=(elapsed + 999) // 1000)
        if final is None or final >= self.end or final > self.deadline:
            raise guard._Hold("stale")
        if self.limit is not None and final >= self.limit.before:
            raise guard._Hold(self.limit.reason)
        self.sent = now

    def record(self, ledger, command):
        if self.sent is not None and self.sent != self.attempted:
            # A crash before this commits leaves the earlier possible-delivery marker.
            _require(ledger.execute("""
                UPDATE roth_execution.delivery SET attempted_at=%s
                WHERE request=%s AND attempted AND attempted_at=%s AND seen IS NULL AND NOT retired
            """, (self.sent, command.request, self.attempted)).rowcount == 1)


_active_exchange = ContextVar("paired_order_exchange", default=None)


def _exchange(command, peer, *, handoff=None, probe=False):
    """Scope the prepared transport to this synchronous call, including the final proof."""
    owner = get_ident()
    once = Lock()

    def take(adapter):
        _require(get_ident() == owner and peer.exchange is adapter and once.acquire(blocking=False))
        if handoff is not None:
            _require(type(handoff) is _Handoff and handoff.command is command and handoff.sent is not None)
        return command, "POST" if handoff is not None else "GET", probe

    token = _active_exchange.set(take)
    try:
        if handoff is None:
            return peer._read(command, "GET")
        return peer._read(command, "POST", before_post=handoff)
    finally:
        # A copied context must also expire when its owning read returns.
        once.acquire(blocking=False)
        _active_exchange.reset(token)


def _take_exchange(adapter):
    take = _active_exchange.get()
    _require(take is not None)
    return take(adapter)


def _observe(command, peer, clock, *, handoff=None):
    """Sample the receipt clock at the exchange, before waiting to record it."""
    try:
        observation = _exchange(command, peer, handoff=handoff)
        return observation, _time(clock) if observation is not None else None, None
    except broker.Malformed as exc:
        return None, None, exc.digest
    except ValueError:
        return None, None, None


def _record(ledger, binding, plan, command, observation, received, malformed):
    if malformed is not None:
        return ex._incident(ledger, ex._delivery(ledger, command), "invalid_order", raw=malformed)
    if observation is None:
        ex._stop(ledger, "lost_receipt")
        return "unknown"
    daily = binding.order_protocol == daily_fees.PROTOCOL
    if daily and observation.daily is not None:
        _, commands, receipts, _ = ex._opening(ledger, binding, plan)
        try:
            daily_fees.review(ledger, plan, commands, receipts, incoming=(command, observation))
        except ValueError:
            return ex._incident(ledger, ex._delivery(ledger, command), "invalid_fill", incoming=observation)
    result = ex._record(ledger, command, observation, received=received, daily=daily,
                        paired=binding.paired_daily is not None)
    if daily and result == "unknown" and observation.status in ("canceled", "expired") and observation.quantity:
        ex._stop(ledger, "incomplete")
    if result in ("canceled", "rejected"):
        ex._stop(ledger, result)
    if result == "unknown" and not observation.terminal:
        return "pending"
    return result


@dataclass(frozen=True)
class _Poll:
    command: journal.Intent
    prior: ex._Delivery
    original: tuple
    state: tuple
    restart: tuple | None = None


def step(db, binding: ex.Binding, plan: guard.Plan, peer, read: Callable[[], guard.Evidence] | daily_pair.Reader,
         clock: Callable[[], datetime], *, eligible: Callable[[], Permission] | None = None,
         send_before: datetime | None = None, stage_source=None) -> str:
    """Advance one delivery. A terminal compound replay can require a separate no-send recheck."""
    return _drive(db, binding, peer, clock,
                  lambda: _advance(db, binding, plan, peer, read, clock, eligible, send_before, stage_source))


def lookup_pending(db, binding: ex.Binding, peer, clock: Callable[[], datetime]) -> str:
    """Recover one attempted paired order by GET only. No plan, submit or confirmation path."""
    _require(binding.compound and binding.paired_daily == "net-accrual-v1"
             and binding.order_protocol == daily_fees.PROTOCOL)
    return _drive(db, binding, peer, clock, lambda: _restart(db, binding))


def _drive(db, binding, peer, clock, prepare):
    if binding.order_protocol is None:
        ex._check_adapter(binding, peer)
    else:
        # The HTTP simulator needs the committed marker and final proof unique to this path.
        from .order_wire import SimulatedOrders
        _require(type(peer) is SimulatedOrders and peer.account == binding.account
                 and peer.daily is (binding.order_protocol == daily_fees.PROTOCOL))
    with ex._writer(db, binding) as owned:
        if not owned:
            return "busy"
        try:
            result = prepare()
            if not isinstance(result, _Poll):
                return result
            # The writer still owns this step, but the gate is free for an operator stop.
            observation = _observe(result.command, peer, clock)
            with ex._locked(db, binding, fixture=True) as ledger:
                plan = result.state[0].plan
                if result.restart is not None:
                    rows, halt = result.restart
                    _require(_restart_rows(ledger) == rows and (halt is None or halt == ledger.halt_at_entry))
                _require(_current(ledger, binding, plan) == result.state
                         and ledger.original(result.command) == result.original
                         and ex._delivery(ledger, result.command) == result.prior)
                return _record(ledger, binding, plan, result.command, *observation)
        except checkpoint.StageLost:
            with ex._transaction(db, binding, fixture=True) as ledger:
                ex._stop(ledger, "checkpoint")
            return "held"
        except (ValueError, TypeError, ArithmeticError, KeyError):
            # The original transaction rolled back. Preserve the stop separately.
            with ex._transaction(db, binding, fixture=True) as ledger:
                ex._stop(ledger, "stage_integrity")
            raise


def _restart_rows(ledger):
    from . import recheck

    # A concurrent operator may set the first stop. The binding, armed flag and
    # any pre-existing reason are checked separately when the gate is locked.
    return tuple(r for r in recheck.snapshot(ledger) if r[0] != "gate" or r[2] is None)


def _restart(db, binding):
    from . import execution_recovery

    with ex._locked(db, binding, fixture=True, probe=True) as ledger:
        rows = _restart_rows(ledger)
        execution_recovery._capture(ledger, binding)
        latest = ledger.execute("""
            SELECT body::text FROM roth_execution.openings ORDER BY opening DESC LIMIT 1
        """).fetchone()
        if latest:
            state = _current(ledger, binding, guard.Plan.model_validate_json(latest[0]))
            remaining = state[2]
            if remaining:
                command = remaining[0]
                delivery = ex._delivery(ledger, command)
                if delivery.attempted:
                    return _pending(ledger, binding, command, delivery, state, rows=rows)
        _require(_restart_rows(ledger) == rows)
        return "held" if ex._gate(db, binding) is not None else "no_lookup"


def _pending(ledger, binding, command, delivery, state, *, rows=None):
    ex._gate(ledger.db, binding)
    if delivery.seen is None:
        ex._stop(ledger, "lost_receipt")
    if binding.order_protocol == daily_fees.PROTOCOL:
        if delivery.seen and delivery.seen.status in ("canceled", "expired"):
            ex._stop(ledger, "incomplete")
            return "held"
        if ledger.execute("SELECT 1 FROM roth_execution.incidents WHERE request=%s LIMIT 1",
                          (command.request,)).fetchone():
            return "held"
    original = ledger.original(command)
    if original[0][0] in ("rejected", "canceled"):
        ex._stop(ledger, "incomplete")
        return "held"
    restart = None
    if rows is not None:
        _require(_restart_rows(ledger) == rows)
        restart = rows, ex._gate(ledger.db, binding)
    return _Poll(command, delivery, original, state, restart)


def _advance(db, binding, plan, peer, read, clock, eligible, send_before, stage_source):
    verify_stage = None
    limit = None
    with ex._locked(db, binding, fixture=True, probe=True) as ledger:
        state = _current(ledger, binding, plan)
        event, prefix, remaining, earliest = state
        command = remaining[0] if remaining else None
        delivery = ex._delivery(ledger, command) if command else None
        if delivery and delivery.attempted:
            return _pending(ledger, binding, command, delivery, state)
        if db.execute("SELECT halt FROM roth_execution.gate").fetchone()[0] is not None:
            return "held"
        if not command:
            stage = ex._opening(ledger, binding, plan)[0]
            if ledger.execute("""SELECT 1 FROM roth_execution.confirmed
                                 WHERE account=%s AND opening=%s AND stage=%s""",
                              (plan.account, plan.opening, stage)).fetchone():
                _require(ex._previous(ledger, binding) == plan)
                if binding.compound and prefix and stage != "rotation":
                    return "recheck"
                return "confirmed"
            if binding.compound and stage != "rotation":
                # Do not turn an interrupted final attestation into a late order or
                # consume stale dispatch evidence. Recovery has its own paired read.
                current = _time(clock)
                if current is None:
                    ex._stop(ledger, "stage_evidence")
                    return "held"
                if current >= guard.opening_window(plan.close, plan.opening)[1]:
                    return "recheck"
        if command:
            # The writer lock spans this check and both delivery transactions.
            # Leave attempted lookups above and terminal confirmation independent
            # of room for a new attempt. Do the scan before acquiring fresh data.
            if binding.compound:
                ex._require_binding_key(ledger)
                try:
                    capacity.require_room(ledger, plan, remaining, paired=binding.paired_daily is not None)
                except ValueError:
                    ex._stop(ledger, "recovery_capacity")
                    return "held"
            if binding.paired_daily is not None:
                window, reason = _purchase_window(binding, plan, command.side)
                if window is not None:
                    if event.issued >= window.claim_before:
                        ex._stop(ledger, reason)
                        return "held"
                    limit = _Capacity(window.handoff_before(len(remaining)), reason)
                elif (command.side == "sell" and _rotation(plan)
                        and event.issued >= pacing.rotation_cutoff(plan, paired=True)):
                    ex._stop(ledger, "rotation_capacity")
                    return "held"
                verify_stage = checkpoint.stage_guard(ledger, binding, event, remaining, stage_source, read)
            try:
                existing = _exchange(command, peer, probe=True)
            except broker.Malformed as exc:
                ex._gate(db, binding)
                return ex._incident(ledger, ex._delivery(ledger, command), "invalid_order", raw=exc.digest)
            except ValueError:
                return "unavailable"
            if existing is not None:
                ex._gate(db, binding)
                return ex._incident(ledger, ex._delivery(ledger, command), "unexpected_order", incoming=existing)
        elif binding.paired_daily is not None and peer.prepared is not None:
            # Include idle and rotation confirmations even though there is no next request.
            verify_stage = checkpoint.stage_guard(ledger, binding, event, remaining, stage_source, read)
        needs_permission = command is not None and plan.reuse_posted and _rotation(plan)
        received = None
        receipt_clock = clock
        try:
            if binding.paired_daily is None:
                reading = guard.Evidence.model_validate(read())
            else:
                clock = _PairedClock(clock)
                reading, received, end = daily_pair.acquire(ledger, binding, plan, prefix, read, earliest, clock)
                if send_before is not None:
                    _require(guard._utc(send_before))
                send_before = min(send_before, end) if send_before is not None else end
        except daily_pair.TransferReview:
            ex._stop(ledger, "transfer_review")
            return "held"
        except daily_pair.TransferUnknown:
            ex._stop(ledger, "transfer_unknown")
            return "held"
        except Exception:
            ex._stop(ledger, "stage_evidence")
            return "held"
        permission = _permission(eligible) if needs_permission else None
        # Keep the operator independent while the clock callback runs.
        access = "handoff" if command else "exclusive"
        if ex._gate(db, binding, access=access) is not None:
            return "held"
        _require(_current(ledger, binding, plan) == state)
        attempted = _time(clock)
        if (attempted is None or (received is not None and not received <= attempted <= end)
                or (command and send_before is not None
                    and (not guard._utc(send_before) or attempted >= send_before))):
            ex._stop(ledger, "stage_evidence")
            return "held"
        if needs_permission and not _permitted(binding, plan, reading.observed, attempted, permission):
            ex._stop(ledger, "proceeds_review")
            return "held"
        result = _validate(ledger, event, prefix, remaining, reading, attempted)
        if result is None:
            return "held"
        if any(q.observed < earliest for q in reading.inventory):
            ex._stop(ledger, "stage_evidence")
            return "held"
        if not command:
            if received is None:
                ex._confirm(ledger, plan, stage, *result, ())
                return "confirmed"
            # Recheck time after the provisional write. Only the confirmation
            # rolls back on expiry. The stop and earlier fills must survive.
            with db.transaction() as savepoint:
                ex._confirm(ledger, plan, stage, *result, ())
                stamp = _time(clock)
                if verify_stage is not None:
                    verify_stage(ledger, confirmation=(stage, ex._proof(plan, stage, *result, ())))
                    # The sealed sender also reserves the final paired comparison.
                    end = send_before  # Already capped by the paired window.
                final = clock.bound() if stamp is not None else None
                if (final is not None and attempted <= final < end
                        and final - reading.observed <= guard.EVIDENCE_AGE):
                    return "confirmed"
                from psycopg import Rollback
                raise Rollback(savepoint)
            ex._stop(ledger, "stage_evidence")
            return "held"
        # Capacity only restricts untouched commands. Pending orders above
        # still require reconciliation after a deadline or a durable stop.
        if command.side == "sell" and _rotation(plan):
            limit = _Capacity(pacing.rotation_cutoff(plan, remaining_sales=len(remaining),
                                                     paired=binding.paired_daily is not None), "rotation_capacity")
        if limit is not None and limit.expired(ledger, attempted):
            return "held"
        if verify_stage is not None:
            verify_stage(ledger)
        if binding.compound and ex._gate(db, binding) is not None:
            return "held"
        if received is not None:
            bound = clock.bound()
            if bound is None or bound >= send_before or bound > reading.observed + guard.EVIDENCE_AGE:
                ex._stop(ledger, "stage_evidence")
                return "held"
            if limit is not None and limit.expired(ledger, bound):
                return "held"
        marker, = ledger.execute("""
            UPDATE roth_execution.delivery AS d SET attempted=true,attempted_at=%s
            WHERE request=%s AND NOT attempted AND NOT retired
            RETURNING d.tableoid,d.ctid::text,d.xmin::text,pg_catalog.sha256(pg_catalog.record_send(d))
        """, (attempted, command.request)).fetchall()

    # Separate commit boundary. A crash on either side of a POST can only lead to lookup.
    permission = _permission(eligible) if needs_permission else None
    with ex._locked(db, binding, fixture=True, handoff=True) as ledger:
        if ledger.halt_at_entry is not None:
            return "held"
        transaction, = ledger.execute("SELECT pg_current_xact_id()::text").fetchone()
        row = ex._delivery(ledger, command)
        _require(row.attempted and row.seen is None and not row.cancel)
        _require(row.attempted_at == attempted and _current(ledger, binding, plan) == state)
        stamp = _time(clock)
        if stamp is None:
            ex._stop(ledger, "stage_evidence")
            return "held"
        if needs_permission and not _permitted(binding, plan, attempted, stamp, permission):
            ex._stop(ledger, "proceeds_review")
            return "held"
        if (_validate(ledger, event, prefix, remaining, reading, stamp) is None or stamp < attempted
                or (send_before is not None and stamp >= send_before)):
            ex._stop(ledger, "stage_evidence")
            return "held"
        if limit is not None and limit.expired(ledger, stamp):
            return "held"

        def proof():
            if verify_stage is not None:
                verify_stage(ledger, marker=marker)
            _send_proof(ledger, transaction, binding, command, attempted)

        handoff = _Handoff(plan, reading, attempted, stamp, clock, send_before, limit,
                           proof=proof, compound=binding.compound, command=command)
        try:
            observation = _observe(command, peer, receipt_clock, handoff=handoff)
        except guard._Hold as exc:
            ex._stop(ledger, limit.reason if limit is not None and exc.args == (limit.reason,) else "stage_evidence")
            return "held"
        finally:
            handoff.record(ledger, command)
        return _record(ledger, binding, plan, command, *observation)
