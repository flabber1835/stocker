"""Dedicated, permanently unarmed Roth ledger. Fixture transitions use test databases only."""

from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
import re
from typing import Literal
from uuid import UUID

from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb
from pydantic import Field, model_validator

from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json

from . import broker, daily_fees, guard_journal as journal
from . import guard_recovery as replay
from .guard import (DefensiveBill, Digest, EntryMode, Evidence, Money, Plan, Record, StockReturn,
                    evaluate, fingerprint, fixed)
from .guard_journal import Intent, _require


class Binding(Record):
    account: UUID
    mandate: Digest
    first: date
    capital: Money
    reuse_posted: bool = False
    order_protocol: Literal["simulated-http-v1", "simulated-daily-v1"] | None = Field(default=None, exclude_if=lambda v: v is None)
    compound: bool = Field(default=False, exclude_if=lambda value: not value)
    defensive_bill: DefensiveBill = None
    stock_return: StockReturn = None
    settled_entry: EntryMode | None = Field(default=None, exclude_if=lambda v: v is None)
    paired_daily: Literal["net-accrual-v1"] | None = Field(default=None, exclude_if=lambda v: v is None)
    income_policy: Literal["verified-div-v1"] | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def _paired_income(self):
        _require(self.income_policy is None or self.compound and self.order_protocol == daily_fees.PROTOCOL
                 and self.paired_daily == "net-accrual-v1")
        return self


class _Delivery(Record):
    request: Digest
    client: str
    attempted: bool
    retired: bool
    cancel: bool
    seen: broker.Observation | None
    attempted_at: datetime | None = Field(default=None, exclude_if=lambda stamp: stamp is None)
    seen_at: datetime | None = Field(default=None, exclude_if=lambda stamp: stamp is None)


class Incident(Record):
    request: Digest
    reason: Literal["invalid_order", "conflict", "invalid_fill", "unexpected_order"]
    previous: broker.Observation | None
    incoming: broker.Observation | None
    raw_sha256: Digest | None


class _Ledger:
    """Reuse the guarded journal's fixed SQL in an independent schema. Never interpolate values."""

    def __init__(self, db, *, read_only_probe=False, halt_at_entry=None):
        self.db = db
        self.read_only_probe = read_only_probe
        self.halt_at_entry = halt_at_entry

    def original(self, command):
        return journal._original(self, command, read_only_probe=self.read_only_probe)

    def execute(self, sql, args=None):
        return self.db.execute(sql.replace("roth_sim", "roth_execution"), args)


def _require_binding_key(ledger):
    # A unique, non-partial key makes KEY SHARE block changes to the binding.
    # An old database can still be stopped, inspected and reconciled.
    _require(ledger.execute("""
        SELECT 1 FROM pg_catalog.pg_index i
        JOIN pg_catalog.pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=i.indkey[0]
        WHERE i.indrelid='roth_execution.gate'::regclass AND a.attname='binding'
          AND i.indnkeyatts=1 AND i.indisunique AND i.indisvalid AND i.indimmediate
          AND i.indpred IS NULL AND i.indexprs IS NULL
        LIMIT 1
    """).fetchone())


def _gate(db, binding, *, probe=False, access="exclusive"):
    if probe:
        # Serialize lookup with retirement, while allowing a manual halt during the GET.
        _require(db.execute("SELECT pg_try_advisory_xact_lock(515,1)").fetchone() == (True,))
        gate = db.execute("SELECT binding::text, armed, halt FROM roth_execution.gate").fetchall()
    elif binding.compound and access == "handoff":
        gate = db.execute("SELECT binding::text, armed, halt FROM roth_execution.gate FOR KEY SHARE").fetchall()
    elif binding.compound and access == "operator":
        gate = db.execute("SELECT binding::text, armed, halt FROM roth_execution.gate FOR NO KEY UPDATE").fetchall()
    else:
        gate = db.execute("SELECT binding::text, armed, halt FROM roth_execution.gate FOR UPDATE").fetchall()
    _require(len(gate) == 1 and Binding.model_validate_json(gate[0][0]) == binding and gate[0][1] is False)
    return gate[0][2]


@contextmanager
def _transaction(db, binding, *, fresh=False, fixture=False, sending=False, readonly=False, probe=False,
                 access="exclusive"):
    binding = Binding.model_validate(binding)
    _require(binding.defensive_bill is None or binding.compound and binding.reuse_posted)
    _require(binding.stock_return is None or binding.order_protocol == daily_fees.PROTOCOL and binding.reuse_posted)
    _require(binding.account.int and int(binding.mandate, 16) and binding.capital > 0)
    test = re.fullmatch("stocker_offline_test_[a-f0-9]{32}", db.info.dbname)
    _require(binding.order_protocol != daily_fees.PROTOCOL or test and binding.compound)
    _require(binding.paired_daily is None or binding.order_protocol == daily_fees.PROTOCOL)
    _require(binding.settled_entry is None or
             binding.paired_daily == "net-accrual-v1" and binding.stock_return == "fixed-sale-v1")
    _require((test or not fixture and db.info.dbname == "aegis_roth_" + binding.account.hex)
             and db.autocommit and db.info.transaction_status == TransactionStatus.IDLE)
    with db.transaction(), localcontext() as ctx:
        ctx.prec = 64
        db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        if probe and readonly:
            db.execute("SET TRANSACTION READ ONLY")
        db.execute("SET LOCAL synchronous_commit = on")
        db.execute("SET LOCAL TIME ZONE 'UTC'")
        db.execute("SET LOCAL search_path = pg_catalog")
        halt = None
        if not fresh:
            halt = _gate(db, binding, probe=probe, access=access)
            if not readonly:
                _require(not db.execute("SELECT 1 FROM roth_execution.fence").fetchone())
            if sending:
                _require(halt is None)
        yield _Ledger(db, read_only_probe=probe and readonly, halt_at_entry=halt)


@contextmanager
def _locked(db, binding, *, fixture=False, sending=False, readonly=False, probe=False, handoff=False):
    """Do not continue an old compound ledger on the strength of a caller's digest."""
    if handoff:
        _require(fixture and not (sending or readonly or probe))
    with _transaction(db, binding, fixture=fixture, sending=sending, readonly=readonly, probe=probe,
                      access="handoff" if handoff else "exclusive") as ledger:
        if binding.compound:
            if handoff:
                _require_binding_key(ledger)
            _require(not ledger.execute("""
                SELECT 1 FROM roth_execution.recoveries
                UNION ALL SELECT 1 FROM roth_execution.activities
                UNION ALL SELECT 1 FROM roth_execution.history WHERE event->>'recovery' IS NOT NULL
                LIMIT 1
            """).fetchone())
        yield ledger


@contextmanager
def _writer(db, binding):
    """Own the entire fixture operation, including the gap between durable transactions."""
    with _transaction(db, binding, fixture=True, fresh=True) as ledger:
        gate = ledger.execute("SELECT binding::text,armed FROM roth_execution.gate").fetchall()
        _require(len(gate) == 1 and Binding.model_validate_json(gate[0][0]) == binding and gate[0][1] is False)
        _require(not ledger.execute("SELECT 1 FROM roth_execution.fence").fetchone())
    owned = db.execute("SELECT pg_try_advisory_lock(515,1)").fetchone()[0]
    try:
        yield owned
    finally:
        if owned:
            _require(db.execute("SELECT pg_advisory_unlock(515,1)").fetchone() == (True,))


def initialize(db, binding: Binding):
    with _transaction(db, binding, fresh=True) as ledger:
        journal._create(ledger)
        if binding.order_protocol == daily_fees.PROTOCOL:
            db.execute("ALTER TABLE roth_execution.openings ADD COLUMN statement_hash text")
        if binding.compound:
            db.execute("""CREATE INDEX ON roth_execution.history (sequence)
                          WHERE event->>'recovery' IS NOT NULL""")
        db.execute("""
            CREATE TABLE roth_execution.gate (
                singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
                binding jsonb NOT NULL, armed boolean NOT NULL DEFAULT false CHECK (NOT armed),
                halt text CHECK (halt ~ '^[a-z][a-z0-9_-]{0,47}$')
            )
        """)
        db.execute("INSERT INTO roth_execution.gate(binding) VALUES (%s)", (Jsonb(binding.model_dump(mode="json")),))
        if binding.compound:
            db.execute("CREATE UNIQUE INDEX gate_binding_key ON roth_execution.gate (binding)")
        db.execute("""
            CREATE TABLE roth_execution.delivery (
                request text PRIMARY KEY REFERENCES roth_execution.intents,
                client text UNIQUE NOT NULL, attempted boolean NOT NULL DEFAULT false,
                retired boolean NOT NULL DEFAULT false CHECK (NOT (retired AND attempted)),
                cancel boolean NOT NULL DEFAULT false,
                broker uuid UNIQUE, seen jsonb, attempted_at timestamptz, seen_at timestamptz,
                CHECK (attempted_at IS NULL OR attempted),
                CHECK (seen_at IS NULL OR seen IS NOT NULL AND attempted_at IS NOT NULL AND seen_at >= attempted_at),
                CHECK ((broker IS NULL) = (seen IS NULL)),
                CHECK (attempted OR seen IS NULL), CHECK (NOT cancel OR seen IS NOT NULL)
            )
        """)
        db.execute("""
            CREATE TABLE roth_execution.confirmed (
                account uuid NOT NULL, opening date NOT NULL, stage text NOT NULL, proof text NOT NULL,
                PRIMARY KEY (account,opening,stage), FOREIGN KEY (account,opening) REFERENCES roth_execution.openings
            )
        """)
        db.execute("""
            CREATE TABLE roth_execution.incidents (
                sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                request text NOT NULL REFERENCES roth_execution.delivery, body jsonb NOT NULL
            )
        """)


def _stop(db, reason):
    _require(type(reason) is str and re.fullmatch("[a-z][a-z0-9_-]{0,47}", reason))
    db.execute("UPDATE roth_execution.gate SET halt=%s WHERE halt IS NULL", (reason,))


def _incident(db, delivery, reason, *, incoming=None, raw=None):
    event = Incident(request=delivery.request, reason=reason, previous=delivery.seen,
                     incoming=incoming, raw_sha256=raw)
    db.execute("INSERT INTO roth_execution.incidents(request,body) VALUES (%s,%s)",
               (event.request, Jsonb(event.model_dump(mode="json"))))
    _stop(db, reason)
    return "conflict"


def halt(db, binding, reason="manual"):
    """A restart cannot lift this stop. In-flight orders still require reconciliation."""
    _require(reason not in ("invalid_order", "conflict", "invalid_fill", "unexpected_order"))
    with _transaction(db, binding, access="operator"):
        _stop(db, reason)


def halted(db, binding):
    """Report the committed stop reason. An earlier order can still be in flight."""
    with _transaction(db, binding, readonly=True, access="operator") as ledger:
        return ledger.halt_at_entry


def _bound(binding, plan):
    if binding.compound:
        from . import capital
        capital.verify(binding, plan)
        return
    _require((plan.account, plan.capital, plan.reuse_posted) ==
             (binding.account, binding.capital, binding.reuse_posted) and plan.opening >= binding.first
             and plan.commitments is None and plan.proceeds_policy is None
             and binding.defensive_bill is None and binding.stock_return is None
             and binding.settled_entry is None and plan.entry is None)


def _opening(db, binding, plan):
    state, _ = _checked_opening(db, binding, plan, capture=False)
    return state


def _checked_opening(db, binding, plan, *, capture):
    """A paired capture also needs the deliveries used to verify daily charges."""
    _bound(binding, plan)
    row = db.execute("""
        SELECT opening, digest, stage, body::text, issued FROM roth_execution.openings
        WHERE account=%s AND opening=%s
    """, (binding.account, plan.opening)).fetchone()
    _require(row and row[1] == fingerprint(plan))
    original, commands, receipts = journal._read(db, binding.account, row[:4])
    _require(original == plan)
    deliveries = None
    if binding.order_protocol == daily_fees.PROTOCOL:
        times = daily_fees.check_pin(db, binding, plan, row[2], commands, receipts, row[4])
        if capture and binding.paired_daily is not None:
            # Recovery compares the entire request-to-issue-time map against the original stages.
            deliveries = _daily_deliveries(db, plan, commands)
            observations = {key: value.seen for key, value in deliveries.items()}
            daily_fees.review_observations(commands, receipts, observations)
        else:
            daily_fees.review(db, plan, commands, receipts, times=times)
    return (row[2], commands, receipts, row[4]), deliveries


def lookup(db, binding, plan) -> tuple[Intent, ...]:
    with _locked(db, binding, readonly=True) as ledger:
        return _opening(ledger, binding, plan)[1]


def _check_confirmation(ledger, plan, stage, receipts, issued):
    cash, balances, _, _ = journal._inventory(plan, receipts, issued)
    _require(ledger.execute("""
        SELECT proof FROM roth_execution.confirmed WHERE account=%s AND opening=%s AND stage=%s
    """, (plan.account, plan.opening, stage)).fetchone() == (_proof(plan, stage, cash, balances),))


def _previous(ledger, binding):
    row = ledger.execute("""
        SELECT body::text FROM roth_execution.openings ORDER BY opening DESC LIMIT 1
    """).fetchone()
    if row is None:
        return None
    plan = Plan.model_validate_json(row[0])
    stage, _, receipts, issued = _opening(ledger, binding, plan)
    if binding.compound:
        if stage == "idle":
            raw, = ledger.execute("""
                SELECT event::text FROM roth_execution.history
                WHERE event->>'kind'='stage' ORDER BY sequence DESC LIMIT 1
            """).fetchone()
            event = journal.Stage.model_validate_json(raw)
            _require(event.plan == plan and event.issued == issued and not event.requests)
            if event.quiet is not None:
                prior = ledger.execute("""
                    SELECT body::text FROM roth_execution.openings WHERE opening=%s
                """, (plan.close,)).fetchone()
                _require(prior and plan.opening > binding.first)
                journal._verify_quiet(event, Plan.model_validate_json(prior[0]))
            else:
                _require(evaluate(plan, event.evidence, issued).stage == "idle")
        for command, result in receipts.items():
            delivery = _delivery(ledger, command)
            _require(delivery.attempted_at and delivery.seen_at and delivery.seen)
            _observation(command, delivery, result, ledger.original(command)[1],
                         daily=binding.order_protocol == daily_fees.PROTOCOL)
    _check_confirmation(ledger, plan, stage, receipts, issued)
    return plan


def _predecessor(ledger, binding, plan, source):
    """Validate the full confirmed checkpoint before acquiring fresh observations."""
    from . import capital, reentry
    _require(binding.compound and type(source) is reentry.Source)
    _bound(binding, plan)
    previous = _previous(ledger, binding)
    _require(previous and previous.opening == plan.close)
    capital.verify_policies(binding, previous, plan)
    stage, _, receipts, _ = _opening(ledger, binding, previous)
    _require(stage != "rotation" and all(row[0] == "filled" for row in receipts.values()))
    return reentry._pinned(ledger, binding, previous, source, False)


def previous(db, binding):
    """The latest pinned, inventory-confirmed plan, or None for a virgin journal only."""
    with _locked(db, binding, readonly=True) as ledger:
        return _previous(ledger, binding)


def _delivery(db, intent):
    row = db.execute("""
        SELECT client,attempted,retired,cancel,broker,seen::text,attempted_at,seen_at
        FROM roth_execution.delivery WHERE request=%s
    """, (intent.request,)).fetchone()
    return _decode_delivery(intent, row)


def _decode_delivery(intent, row):
    _require(row and row[0] == broker.client_id(intent))
    seen = broker.Observation.model_validate_json(row[5]) if row[5] is not None else None
    _require(row[4] == (seen.broker if seen else None))
    return _Delivery(request=intent.request, client=row[0], attempted=row[1], retired=row[2],
                     cancel=row[3], seen=seen, attempted_at=row[6], seen_at=row[7])


def _daily_deliveries(db, plan, commands):
    rows = db.execute("""
        SELECT i.request,d.client,d.attempted,d.retired,d.cancel,d.broker,d.seen::text,d.attempted_at,d.seen_at
        FROM roth_execution.intents i JOIN roth_execution.delivery d USING(request)
        WHERE i.account=%s AND i.opening=%s LIMIT %s
    """, (plan.account, plan.opening, len(commands) + 1)).fetchall()
    by_request = {row[0]: row[1:] for row in rows}
    _require(len(rows) == len(by_request) == len(commands)
             and by_request.keys() == {c.request for c in commands})
    return {c.request: _decode_delivery(c, by_request[c.request]) for c in commands}


def status(db, binding, intent):
    with _locked(db, binding, readonly=True) as ledger:
        previous, _ = journal._original(ledger, intent)
        row = _delivery(ledger, intent)
        return previous[0] if row.attempted else "retired" if row.retired else "ready"


def _check_adapter(binding, adapter):
    _require(binding.order_protocol is None and type(adapter) is broker._Fixture and adapter.account == binding.account)


def _after_observation(latest, evidence, issued):
    if latest is not None:
        _require(latest <= evidence.observed <= issued and
                 all(latest <= q.observed <= evidence.observed for q in evidence.inventory))


def _after_delivery(db, opening, evidence, now):
    latest, = db.execute("""
        SELECT max(seen_at) FROM roth_execution.delivery JOIN roth_execution.intents USING (request)
        WHERE opening=%s
    """, (opening,)).fetchone()
    _after_observation(latest, evidence, now)


def _claim(db, binding, plan, evidence, now, recovery):
    _bound(binding, plan)
    _require(not binding.compound or recovery is None)
    prior = db.execute("""
        SELECT opening,stage FROM roth_execution.openings ORDER BY opening DESC LIMIT 1
    """).fetchone()
    if not prior:
        _require(plan.opening == binding.first)
    elif prior[0] != plan.opening:
        # A later compound day must start through dispatch.begin_next.
        _require(not binding.compound)
        _previous(db, binding)
    if prior:
        _after_delivery(db, prior[0], evidence, now)
    return _record_stage(db, binding, plan, evidence, now, recovery)


def _record_stage(db, binding, plan, evidence, now, recovery, *, statement=None):
    group = journal._claim(db, plan, evidence, now, recovery, statement=statement,
                           income_enabled=binding.income_policy is not None)
    for command in group:
        db.execute("""
            INSERT INTO roth_execution.delivery (request,client) VALUES (%s,%s)
        """, (command.request, broker.client_id(command)))
    if binding.compound:
        from . import capacity
        capacity.require_room(db, plan, group, paired=binding.paired_daily is not None)
    return group


def _consistent(old, new, *, paired=False):
    if old is None:
        return True
    if old.broker != new.broker or new.quantity < old.quantity:
        return False
    if old.updated_at and (new.first_update != old.first_update or not new.updated_at
                           or new.updated_at < old.updated_at):
        return False
    # A checkpoint may span multiple replies. Compare the earliest new
    # evidence available, without redating an unchanged inherited update.
    introduced = new.first_update if old.updated_at is None else new.updated_at
    if old.lower_bound and introduced and introduced != old.updated_at and introduced < old.lower_bound:
        return False
    n = len(old.partials)
    if new.partials[:n] != old.partials:
        return False
    if paired and old.quantity and new.quantity > old.quantity:
        if len(new.partials) <= n:
            return False
        sample = new.partials[n]
        if (sample.quantity != old.quantity or sample.price != old.price or sample.by != old.quantity_by
                or old.instant is not None and sample.instant != old.instant):
            return False
    if (old.created_at is not None and new.created_at != old.created_at
            or old.submitted_at is not None and new.submitted_at != old.submitted_at
            or old.acknowledged_by and new.acknowledged_by != old.acknowledged_by
            or old.first_fill_by and (not new.first_fill_by or new.first_fill_by > old.first_fill_by)
            or old.lower_bound and any(stamp > old.lower_bound for stamp in new.order_times())
            or new.first_fill_by and any(stamp > new.first_fill_by for stamp in new.order_times())):
        return False
    if old.terminal and (new.status != old.status or new.quantity != old.quantity):
        return False
    if old.lower_bound and (not new.lower_bound or new.lower_bound < old.lower_bound):
        return False
    if new.quantity == old.quantity:
        if old.quantity_by is not None and (new.quantity_by != old.quantity_by
                                            or new.instant and new.instant > (old.quantity_by, 0)):
            return False
        return (new.partials == old.partials and new.price == old.price
                and (old.filled is None or new.instant == old.instant)
                and (old.fee is None or new.fee == old.fee))
    if old.quantity and new.quantity * new.price <= old.quantity * old.price:
        return False
    return not old.fee or new.fee is not None and new.fee >= old.fee


def _update_time(seen, lower, received):
    if seen.updated_at is not None:
        skew = timedelta(seconds=2)
        _require(received is not None and (lower - skew, 0) <= seen.first_update
                 <= seen.updated_at <= (received + skew, 0))


def _order_time(seen, opening, issued, attempted, received):
    """Check each supplied order timestamp against independently recorded bounds."""
    lower = attempted or issued
    _update_time(seen, lower, received)
    if seen.acknowledged_by is not None:
        _require(received and lower <= seen.acknowledged_by <= received
                 and (seen.created_at is None or seen.created_at <= (seen.acknowledged_by, 0)))
    if seen.quantity_by is not None:
        _require(received and lower <= seen.quantity_by <= received
                 and (not seen.lower_bound or seen.lower_bound <= (seen.quantity_by, 0)))
    if seen.first_fill_by:
        _require((lower, 0) <= seen.first_fill_by
                 and (received is None or seen.first_fill_by <= (received, 0))
                 and (seen.lower_bound is None or seen.first_fill_by <= seen.lower_bound))
    last = lower
    for row in seen.partials:
        _require(received and last <= row.by <= received)
        if row.instant:
            _require((lower, 0) <= row.instant <= (row.by, 0)
                     and (not seen.instant or row.instant <= seen.instant))
        last = row.by
    times = seen.order_times()
    if not times and not seen.lower_bound:
        return
    close = closing_calendar(opening).session_close(opening).to_pydatetime()
    _require(seen.lower_bound is None or seen.lower_bound <= (close, 0))
    _require(issued <= lower and (attempted is None) == (received is None))
    _require(all((lower, 0) <= stamp <= (close, 0)
                 and (received is None or stamp <= (received, 0))
                 and (seen.first_fill_by is None or stamp <= seen.first_fill_by)
                 and (seen.lower_bound is None or stamp <= seen.lower_bound) for stamp in times))


def _delivery_time(delivery, previous, issued, opening):
    """Validate the stored time before using or replacing its precision evidence."""
    seen = delivery.seen
    if seen:
        _order_time(seen, opening, issued, delivery.attempted_at, delivery.seen_at)
    bound = seen.lower_bound if seen else None
    if bound:
        _require(bound >= (issued, 0))
        if delivery.attempted_at is not None:
            _require(delivery.seen_at and (delivery.attempted_at, 0) <= bound <= (delivery.seen_at, 0))
    if previous[0] == "partial":
        _require(bound and seen.broker == previous[1] and seen.quantity >= previous[2] and bound[0] >= previous[5])
        _require(not previous[4] or seen.fee is not None and seen.fee >= previous[4])
        if seen.quantity == previous[2]:
            _require(seen.instant and seen.filled == previous[5] and seen.fee == previous[4])


def _observation(command, delivery, previous, issued, *, daily=False):
    if delivery.seen is None:
        _require(not delivery.cancel and previous[0] == "unknown")
        return
    _require(delivery.attempted and not delivery.retired)
    _delivery_time(delivery, previous, issued, command.opening)
    _require(daily or delivery.seen.daily is None)
    receipt = delivery.seen.receipt(command)
    if receipt:
        _require(replay._match(command, issued, receipt, daily=daily) == previous)
    elif previous[0] != "unknown":
        _require(previous[0] == "partial")


def _carry(delivery, observation, received, *, paired=False):
    prior = delivery.seen
    updates = {"acknowledged_by": received}
    if prior and prior.broker == observation.broker:
        updates["acknowledged_by"] = prior.acknowledged_by or delivery.seen_at
        samples = prior.partials
        if paired and 0 < prior.quantity < observation.quantity:
            samples += (broker.Partial(quantity=prior.quantity, price=prior.price, instant=prior.instant,
                                       by=prior.quantity_by or delivery.seen_at),)
        updates["partials"] = samples
        if prior.updated_at:
            updates["first_update"] = prior.first_update
            updates["updated_at"] = observation.updated_at or prior.updated_at
        for field in ("created_at", "submitted_at"):
            if getattr(observation, field) is None:
                updates[field] = getattr(prior, field)
        if observation.quantity and not observation.filled and prior.lower_bound:
            # Never turn a lower bound from a prior partial into a new fill time.
            updates["last_known"] = prior.lower_bound
    if observation.quantity:
        if prior and prior.broker == observation.broker and prior.quantity == observation.quantity:
            if prior.quantity_by is not None or prior.instant is None:
                updates["quantity_by"] = prior.quantity_by or delivery.seen_at
        elif paired or observation.instant is None:
            updates["quantity_by"] = received
        bounds = [observation.instant, (received, 0) if received else None]
        if prior and prior.quantity and prior.broker == observation.broker:
            bounds.extend((prior.first_fill_by, prior.lower_bound))
            if delivery.seen_at:
                bounds.append((delivery.seen_at, 0))
        updates["first_fill_by"] = min((t for t in bounds if t), default=None)
    return observation.model_copy(update=updates)


def _record(db, command, observation, *, received=None, daily=False, paired=False):
    old, issued = journal._original(db, command)
    delivery = _delivery(db, command)
    _require(delivery.attempted)
    try:
        _delivery_time(delivery, old, issued, command.opening)
    except ValueError:
        return _incident(db, delivery, "invalid_fill", incoming=observation)
    if delivery.attempted_at is not None:
        if (received is None or received < (delivery.seen_at or delivery.attempted_at)
                or observation.filled and not observation.within(delivery.attempted_at, received)):
            return _incident(db, delivery, "invalid_fill", incoming=observation)
    else:
        _require(received is None)
    incoming = observation
    observation = _carry(delivery, observation, received, paired=paired)
    if (len(observation.partials) > 4 or incoming.updated_at and observation.lower_bound
            and incoming.updated_at < observation.lower_bound):
        return _incident(db, delivery, "invalid_fill", incoming=incoming)
    if not _consistent(delivery.seen, observation, paired=paired) or db.execute("""
        SELECT 1 FROM roth_execution.delivery WHERE broker=%s AND request<>%s
    """, (observation.broker, command.request)).fetchone():
        return _incident(db, delivery, "conflict", incoming=incoming)
    try:
        _order_time(observation, command.opening, issued, delivery.attempted_at, received)
        _require(daily or observation.daily is None)
        receipt = observation.receipt(command)
        if observation.filled:
            _require(observation.instant >= (issued, 0))
        if receipt:
            event = journal._receipt(command, issued, receipt.outcome, receipt.broker,
                                     receipt.quantity, receipt.gross, receipt.fee, receipt.filled, None,
                                     daily=daily)
            _require(event == old or journal._compatible(old, event))
    except ValueError:
        return _incident(db, delivery, "invalid_fill", incoming=incoming)
    db.execute("""
        UPDATE roth_execution.delivery SET broker=%s,seen=%s,seen_at=%s WHERE request=%s
    """, (observation.broker, Jsonb(observation.model_dump(mode="json")), received, command.request))
    if receipt and old != event:
        journal._save(db, command, event, None)
    return receipt.outcome if receipt else "unknown"


def _result(db, command, adapter, method):
    try:
        observed = adapter._read(command, method)
    except broker.Malformed as exc:
        return _incident(db, _delivery(db, command), "invalid_order", raw=exc.digest)
    except ValueError:
        # No positive proof of non-acceptance. A lookup can resolve a lost response.
        return "unknown"
    if observed is None:
        return "unknown"
    return _record(db, command, observed)


def _ready(plan, evidence, now, command, adapter):
    stamp = now if adapter.clock is None else adapter.clock()
    return stamp >= now and evaluate(plan, evidence, stamp).stage == command.side


def run(db, binding, plan: Plan, evidence: Evidence, now, adapter, *, recovery=None) -> tuple[Intent, ...]:
    """Return committed identities, never a claim that the stage filled. No resumed submissions."""
    _require(not binding.compound)
    _check_adapter(binding, adapter)
    with _locked(db, binding, fixture=True, sending=True) as ledger:
        group = _claim(ledger, binding, plan, evidence, now, recovery)
    for command in group:
        with _locked(db, binding, fixture=True, sending=True, probe=True) as ledger:
            try:
                existing = adapter._read(command, "GET")
            except broker.Malformed as exc:
                _gate(db, binding)
                _incident(ledger, _delivery(ledger, command), "invalid_order", raw=exc.digest)
                break
            except ValueError:
                break
            halt = _gate(db, binding)
            if existing is not None:
                _incident(ledger, _delivery(ledger, command), "unexpected_order", incoming=existing)
                break
            _require(halt is None)
            if not _ready(plan, evidence, now, command, adapter):
                break
            _require(_delivery(ledger, command).attempted is False)
            _require(ledger.execute("""
                UPDATE roth_execution.delivery SET attempted=true WHERE request=%s AND NOT attempted AND NOT retired
            """, (command.request,)).rowcount == 1)
        # The possible-delivery marker is now durable, including across a lost commit response.
        with _locked(db, binding, fixture=True, sending=True) as ledger:
            delivery = _delivery(ledger, command)
            _require(delivery.attempted and not delivery.cancel and delivery.seen is None)
            if not _ready(plan, evidence, now, command, adapter):
                break
            outcome = _result(ledger, command, adapter, "POST")
        if outcome != "filled":
            break
    return group


def recover(db, binding, intent, adapter):
    """After a crash or ambiguous acknowledgement always look up the original. Never submit."""
    _require(not binding.compound)
    _check_adapter(binding, adapter)
    with _locked(db, binding, fixture=True) as ledger:
        journal._original(ledger, intent)
        row = _delivery(ledger, intent)
        if not row.attempted:
            return "retired" if row.retired else "ready"
        return _result(ledger, intent, adapter, "GET")


def reconcile(db, binding, intent, raw: bytes, *, fees=None, timestamps=None):
    """Import a cumulative synthetic broker observation under the original command."""
    _require(not binding.compound and binding.order_protocol is None)
    with _locked(db, binding, fixture=True) as ledger:
        journal._original(ledger, intent)
        delivery = _delivery(ledger, intent)
        _require(delivery.attempted)
        try:
            observation = broker.decode(intent, raw, fees=fees, timestamps=timestamps)
        except broker.Malformed as exc:
            return _incident(ledger, delivery, "invalid_order", raw=exc.digest)
        return _record(ledger, intent, observation)


def cancel(db, binding, intent, adapter):
    """An acknowledged cancel is still unresolved. No retry even if the response was lost."""
    _require(not binding.compound)
    _check_adapter(binding, adapter)
    with _locked(db, binding, fixture=True, sending=True) as ledger:
        journal._original(ledger, intent)
        delivery = _delivery(ledger, intent)
        _require(delivery.seen and not delivery.seen.terminal and delivery.seen.status != "pending_cancel"
                 and not delivery.cancel)
        ledger.execute("UPDATE roth_execution.delivery SET cancel=true WHERE request=%s", (intent.request,))
    with _locked(db, binding, fixture=True, sending=True) as ledger:
        latest = _delivery(ledger, intent)
        _require(latest.cancel and not latest.seen.terminal and latest.seen.broker == delivery.seen.broker)
        try:
            adapter._cancel(latest.seen.broker)
        except ValueError:
            pass
    return "unknown"


def _proof(plan, stage, cash, holdings, retired=()):
    data = dict(plan=fingerprint(plan), stage=stage, cash=str(fixed(cash, 2)),
                retired=[c.request for c in retired],
                positions=sorted((str(asset), symbol, str(fixed(qty, 9)))
                                 for (asset, symbol), qty in holdings.items()))
    return sha256(canonical_json(data)).hexdigest()


def _suffix(db, plan, commands, receipts, *, recorded):
    """Recheck the original ordered group. No broker outcome is inferred for a skipped command."""
    _require(db.execute("""
        SELECT max(opening) FROM roth_execution.openings
    """).fetchone() == (plan.opening,))
    _require(db.execute("SELECT halt IS NOT NULL FROM roth_execution.gate").fetchone() == (True,))
    untouched = []
    can_send = True
    for command in commands:
        row = _delivery(db, command)
        result = receipts[command]
        if not row.attempted:
            _require(row.retired == recorded and not row.cancel and row.seen is None
                     and result == ("unknown", None, None, None, None, None))
            untouched.append(command)
            continue
        _require(can_send and not untouched and not row.retired and row.seen and row.seen.terminal)
        receipt = row.seen.receipt(command)
        _require(receipt and (receipt.outcome == "filled" or receipt.quantity is None))
        _, issued = journal._original(db, command)
        _require(result == journal._receipt(command, issued, receipt.outcome, receipt.broker,
                                            receipt.quantity, receipt.gross, receipt.fee, receipt.filled, None))
        can_send = receipt.outcome == "filled"
    _require(untouched)
    return tuple(untouched)


def _matches(plan, receipts, issued, cash, holdings, open_orders, retired):
    actual = {c: result for c, result in receipts.items() if c not in retired}
    expected, balances, _, _ = journal._inventory(plan, actual, issued)
    _require(type(holdings) is dict and type(open_orders) is tuple)
    return (not open_orders and balances.keys() == holdings.keys() and expected == fixed(cash, 2)
            and all(fixed(holdings[key], 9) == value for key, value in balances.items()))


def _confirm(db, plan, stage, cash, holdings, retired):
    proof = _proof(plan, stage, cash, holdings, retired)
    db.execute("""
        INSERT INTO roth_execution.confirmed VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING
    """, (plan.account, plan.opening, stage, proof))
    _require(db.execute("""
        SELECT proof FROM roth_execution.confirmed WHERE account=%s AND opening=%s AND stage=%s
    """, (plan.account, plan.opening, stage)).fetchone() == (proof,))


def retire_unsent(db, binding, plan, *, cash: Decimal, holdings: dict, open_orders: tuple) -> tuple[Intent, ...]:
    """Close an untouched suffix on a stopped fixture only. Preserve UNKNOWN and the stop."""
    _require(not binding.compound)
    with _locked(db, binding, fixture=True) as ledger:
        _require(db.execute("SELECT pg_try_advisory_xact_lock(515,1)").fetchone() == (True,))
        _require(not db.execute("SELECT 1 FROM roth_execution.incidents LIMIT 1").fetchone())
        stage, commands, receipts, issued = _opening(ledger, binding, plan)
        retired = _suffix(ledger, plan, commands, receipts, recorded=False)
        _require(_matches(plan, receipts, issued, cash, holdings, open_orders, retired))
        _require(db.execute("""
            UPDATE roth_execution.delivery SET retired=true
            WHERE request=ANY(%s) AND NOT attempted AND NOT retired AND seen IS NULL AND NOT cancel
        """, ([c.request for c in retired],)).rowcount == len(retired))
        _confirm(ledger, plan, stage, cash, holdings, retired)
        return retired


def confirm(db, binding, plan, *, cash: Decimal, holdings: dict, open_orders: tuple = ()):
    _require(not binding.compound)
    with _locked(db, binding, fixture=True) as ledger:
        stage, commands, receipts, issued = _opening(ledger, binding, plan)
        retired = ()
        if db.execute("""
            SELECT 1 FROM roth_execution.delivery JOIN roth_execution.intents USING (request)
            WHERE opening=%s AND retired LIMIT 1
        """, (plan.opening,)).fetchone():
            retired = _suffix(ledger, plan, commands, receipts, recorded=True)
        elif any(r[0] in ("unknown", "partial") for r in receipts.values()):
            return False
        if not _matches(plan, receipts, issued, cash, holdings, open_orders, retired):
            _stop(db, "inventory")
            return False
        _confirm(ledger, plan, stage, cash, holdings, retired)
        return True


def capture(db, binding) -> bytes:
    from .execution_recovery import capture as export
    return export(db, binding)


def restore(db, binding, data, digest):
    from .execution_recovery import restore as replay
    return replay(db, binding, data, digest)
