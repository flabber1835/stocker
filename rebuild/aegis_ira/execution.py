"""Dedicated, permanently unarmed Roth ledger. Fixture transitions use test databases only."""

from contextlib import contextmanager
from datetime import date
from decimal import Decimal, localcontext
from hashlib import sha256
import re
from typing import Annotated, Literal
from uuid import UUID

from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb
from pydantic import Field

from stocker_batch.postgres import canonical_json

from . import broker, guard_journal as journal
from .guard import Digest, Evidence, Money, Plan, Record, evaluate, fingerprint, fixed
from .guard_journal import Intent, _require


class Binding(Record):
    account: UUID
    mandate: Digest
    first: date
    capital: Money
    reuse_posted: bool = False


class _Delivery(Record):
    request: Digest
    client: str
    quote: Decimal
    slippage_bps: Annotated[int, Field(ge=0, le=100)]
    attempted: bool
    cancel: bool
    seen: broker.Observation | None


class Incident(Record):
    request: Digest
    reason: Literal["invalid_order", "conflict", "invalid_fill", "unexpected_order", "slippage"]
    previous: broker.Observation | None
    incoming: broker.Observation | None
    raw_sha256: Digest | None


class _Ledger:
    """Reuse the guarded journal's fixed SQL in an independent schema. Never interpolate values."""

    def __init__(self, db):
        self.db = db

    def execute(self, sql, args=None):
        return self.db.execute(sql.replace("roth_sim", "roth_execution"), args)


@contextmanager
def _locked(db, binding, *, fresh=False, fixture=False, sending=False, readonly=False):
    binding = Binding.model_validate(binding)
    _require(binding.account.int and int(binding.mandate, 16) and binding.capital > 0)
    test = re.fullmatch("stocker_offline_test_[a-f0-9]{32}", db.info.dbname)
    _require((test or not fixture and db.info.dbname == "aegis_roth_" + binding.account.hex)
             and db.autocommit and db.info.transaction_status == TransactionStatus.IDLE)
    with db.transaction(), localcontext() as ctx:
        ctx.prec = 64
        db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        db.execute("SET LOCAL synchronous_commit = on")
        db.execute("SET LOCAL TIME ZONE 'UTC'")
        db.execute("SET LOCAL search_path = pg_catalog")
        if not fresh:
            gate = db.execute("SELECT binding::text, armed, halt FROM roth_execution.gate FOR UPDATE").fetchall()
            _require(len(gate) == 1 and Binding.model_validate_json(gate[0][0]) == binding and gate[0][1] is False)
            if not readonly:
                _require(not db.execute("SELECT 1 FROM roth_execution.fence").fetchone())
            if sending:
                _require(gate[0][2] is None)
        yield _Ledger(db)


def initialize(db, binding: Binding):
    with _locked(db, binding, fresh=True) as ledger:
        journal._create(ledger)
        db.execute("""
            CREATE TABLE roth_execution.gate (
                singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
                binding jsonb NOT NULL, armed boolean NOT NULL DEFAULT false CHECK (NOT armed),
                halt text CHECK (halt ~ '^[a-z][a-z0-9_-]{0,47}$')
            )
        """)
        db.execute("INSERT INTO roth_execution.gate(binding) VALUES (%s)", (Jsonb(binding.model_dump(mode="json")),))
        db.execute("""
            CREATE TABLE roth_execution.delivery (
                request text PRIMARY KEY REFERENCES roth_execution.intents,
                client text UNIQUE NOT NULL, quote numeric NOT NULL CHECK (quote>0),
                slippage_bps int NOT NULL CHECK (slippage_bps BETWEEN 0 AND 100),
                attempted boolean NOT NULL DEFAULT false, cancel boolean NOT NULL DEFAULT false,
                broker uuid UNIQUE, seen jsonb,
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
    db.execute("UPDATE roth_execution.gate SET halt=coalesce(halt,%s)", (reason,))


def _incident(db, delivery, reason, *, incoming=None, raw=None):
    event = Incident(request=delivery.request, reason=reason, previous=delivery.seen,
                     incoming=incoming, raw_sha256=raw)
    db.execute("INSERT INTO roth_execution.incidents(request,body) VALUES (%s,%s)",
               (event.request, Jsonb(event.model_dump(mode="json"))))
    _stop(db, reason)
    return "conflict"


def halt(db, binding, reason="manual"):
    """A restart cannot lift this stop. In-flight orders still require reconciliation."""
    _require(reason not in ("invalid_order", "conflict", "invalid_fill", "unexpected_order", "slippage"))
    with _locked(db, binding):
        _stop(db, reason)


def halted(db, binding):
    with _locked(db, binding, readonly=True):
        return db.execute("SELECT halt FROM roth_execution.gate").fetchone()[0]


def _bound(binding, plan):
    _require((plan.account, plan.capital, plan.reuse_posted) ==
             (binding.account, binding.capital, binding.reuse_posted) and plan.opening >= binding.first)


def _opening(db, binding, plan):
    _bound(binding, plan)
    row = db.execute("""
        SELECT opening, digest, stage, body::text, issued FROM roth_execution.openings
        WHERE account=%s AND opening=%s
    """, (binding.account, plan.opening)).fetchone()
    _require(row and row[1] == fingerprint(plan))
    original, commands, receipts = journal._read(db, binding.account, row[:4])
    _require(original == plan)
    return row[2], commands, receipts, row[4]


def lookup(db, binding, plan) -> tuple[Intent, ...]:
    with _locked(db, binding, readonly=True) as ledger:
        return _opening(ledger, binding, plan)[1]


def _previous(ledger, binding):
    row = ledger.execute("""
        SELECT body::text FROM roth_execution.openings ORDER BY opening DESC LIMIT 1
    """).fetchone()
    if row is None:
        return None
    plan = Plan.model_validate_json(row[0])
    stage, _, receipts, issued = _opening(ledger, binding, plan)
    cash, balances, _, _ = journal._inventory(plan, receipts, issued)
    _require(ledger.execute("""
        SELECT proof FROM roth_execution.confirmed WHERE account=%s AND opening=%s AND stage=%s
    """, (binding.account, plan.opening, stage)).fetchone() == (_proof(plan, stage, cash, balances),))
    return plan


def previous(db, binding):
    """The latest pinned, inventory-confirmed plan, or None for a virgin journal only."""
    with _locked(db, binding, readonly=True) as ledger:
        return _previous(ledger, binding)


def _delivery(db, intent):
    row = db.execute("""
        SELECT client,quote,slippage_bps,attempted,cancel,broker,seen::text
        FROM roth_execution.delivery WHERE request=%s
    """, (intent.request,)).fetchone()
    _require(row and row[0] == broker.client_id(intent))
    seen = broker.Observation.model_validate_json(row[6]) if row[6] is not None else None
    _require(row[5] == (seen.broker if seen else None))
    return _Delivery(request=intent.request, client=row[0], quote=row[1], slippage_bps=row[2],
                     attempted=row[3], cancel=row[4], seen=seen)


def status(db, binding, intent):
    with _locked(db, binding, readonly=True) as ledger:
        previous, _ = journal._original(ledger, intent)
        return previous[0] if _delivery(ledger, intent).attempted else "ready"


def _check_adapter(binding, adapter):
    _require(type(adapter) is broker._Fixture and adapter.account == binding.account
             and type(adapter.slippage_bps) is int and 0 <= adapter.slippage_bps <= 100)


def _claim(db, binding, plan, evidence, now, recovery, limit):
    _bound(binding, plan)
    prior = db.execute("""
        SELECT opening,stage FROM roth_execution.openings ORDER BY opening DESC LIMIT 1
    """).fetchone()
    if not prior:
        _require(plan.opening == binding.first)
    elif prior[0] != plan.opening:
        _previous(db, binding)
    group = journal._claim(db, plan, evidence, now, recovery)
    quotes = {q.asset: q.price for q in evidence.quotes}
    for command in group:
        db.execute("""
            INSERT INTO roth_execution.delivery (request,client,quote,slippage_bps) VALUES (%s,%s,%s,%s)
        """, (command.request, broker.client_id(command), quotes[command.asset], limit))
    return group


def _consistent(old, new):
    if old is None:
        return True
    if old.broker != new.broker or new.quantity < old.quantity:
        return False
    if old.terminal and (new.status != old.status or new.quantity != old.quantity):
        return False
    if new.quantity == old.quantity:
        return (new.price == old.price and (old.filled is None or new.filled == old.filled)
                and (old.fee is None or new.fee == old.fee))
    if old.quantity and new.quantity * new.price <= old.quantity * old.price:
        return False
    return ((not old.fee or new.fee is None or new.fee >= old.fee)
            and (not old.filled or new.filled is None or new.filled >= old.filled))


def _slipped(command, delivery, observation):
    if not observation.quantity:
        return False
    direction = 1 if command.side == "buy" else -1
    return direction * (observation.price - delivery.quote) * 10000 > delivery.quote * delivery.slippage_bps


def _record(db, command, observation):
    old, issued = journal._original(db, command)
    delivery = _delivery(db, command)
    _require(delivery.attempted)
    if not _consistent(delivery.seen, observation) or db.execute("""
        SELECT 1 FROM roth_execution.delivery WHERE broker=%s AND request<>%s
    """, (observation.broker, command.request)).fetchone():
        return _incident(db, delivery, "conflict", incoming=observation)
    try:
        receipt = observation.receipt(command)
        if observation.filled:
            _require(observation.filled >= issued)
        if receipt:
            event = journal._receipt(command, issued, receipt.outcome, receipt.broker,
                                     receipt.quantity, receipt.gross, receipt.fee, receipt.filled, None)
            _require(event == old or journal._compatible(old, event))
    except ValueError:
        return _incident(db, delivery, "invalid_fill", incoming=observation)
    db.execute("""
        UPDATE roth_execution.delivery SET broker=%s,seen=%s WHERE request=%s
    """, (observation.broker, Jsonb(observation.model_dump(mode="json")), command.request))
    if receipt and old != event:
        journal._save(db, command, event, None)
    if _slipped(command, delivery, observation):
        if delivery.seen != observation:
            _incident(db, delivery, "slippage", incoming=observation)
        return "slippage"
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
    _check_adapter(binding, adapter)
    with _locked(db, binding, fixture=True, sending=True) as ledger:
        group = _claim(ledger, binding, plan, evidence, now, recovery, adapter.slippage_bps)
    for command in group:
        try:
            existing = adapter._read(command, "GET")
        except broker.Malformed as exc:
            with _locked(db, binding, fixture=True) as ledger:
                _incident(ledger, _delivery(ledger, command), "invalid_order", raw=exc.digest)
            break
        except ValueError:
            break
        with _locked(db, binding, fixture=True, sending=True) as ledger:
            if existing is not None:
                _incident(ledger, _delivery(ledger, command), "unexpected_order", incoming=existing)
                break
            if not _ready(plan, evidence, now, command, adapter):
                break
            _require(_delivery(ledger, command).attempted is False)
            _require(ledger.execute("""
                UPDATE roth_execution.delivery SET attempted=true WHERE request=%s AND NOT attempted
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
    _check_adapter(binding, adapter)
    with _locked(db, binding, fixture=True) as ledger:
        journal._original(ledger, intent)
        if not _delivery(ledger, intent).attempted:
            return "ready"
        return _result(ledger, intent, adapter, "GET")


def reconcile(db, binding, intent, raw: bytes, *, fees=None, timestamps=None):
    """Import a cumulative synthetic broker observation under the original command."""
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


def _proof(plan, stage, cash, holdings):
    data = dict(plan=fingerprint(plan), stage=stage, cash=str(fixed(cash, 2)),
                positions=sorted((str(asset), symbol, str(fixed(qty, 9)))
                                 for (asset, symbol), qty in holdings.items()))
    return sha256(canonical_json(data)).hexdigest()


def confirm(db, binding, plan, *, cash: Decimal, holdings: dict, open_orders: tuple = ()):
    with _locked(db, binding, fixture=True) as ledger:
        stage, commands, receipts, issued = _opening(ledger, binding, plan)
        if any(r[0] in ("unknown", "partial") for r in receipts.values()):
            return False
        expected, balances, _, _ = journal._inventory(plan, receipts, issued)
        _require(type(holdings) is dict and type(open_orders) is tuple)
        if (open_orders or balances.keys() != holdings.keys() or expected != fixed(cash, 2)
                or any(fixed(holdings[key], 9) != value for key, value in balances.items())):
            _stop(db, "inventory")
            return False
        proof = _proof(plan, stage, cash, holdings)
        ledger.execute("""
            INSERT INTO roth_execution.confirmed VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING
        """, (binding.account, plan.opening, stage, proof))
        _require(ledger.execute("""
            SELECT proof FROM roth_execution.confirmed WHERE account=%s AND opening=%s AND stage=%s
        """, (binding.account, plan.opening, stage)).fetchone() == (proof,))
        return True


def capture(db, binding) -> bytes:
    from .execution_recovery import capture as export
    return export(db, binding)


def restore(db, binding, data, digest):
    from .execution_recovery import restore as replay
    return replay(db, binding, data, digest)
