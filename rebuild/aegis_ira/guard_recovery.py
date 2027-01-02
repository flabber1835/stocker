"""In-memory recovery drill for one disposable simulation account. No application, file or network API."""
from decimal import localcontext
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, TypeAdapter

from . import guard_journal as journal
from .guard import Digest, Record, fixed
from .guard_journal import Receipt, Stage, _require
from stocker_batch.postgres import canonical_json


_LIMIT = 16 << 20
_MAX_EVENTS = 20_000
_Event = Annotated[Stage | Receipt, Field(discriminator="kind")]
_EVENT = TypeAdapter(_Event)


class _Conflict(Record):
    id: Annotated[int, Field(gt=0)]
    receipt: Receipt
    duplicate_of: Digest | None
    external: bool
    review: Digest | None


class _Image(Record):
    version: Literal["held-roth-simulation/3"]
    account: UUID
    history: Annotated[tuple[_Event, ...], Field(min_length=1, max_length=_MAX_EVENTS)]
    conflicts: Annotated[tuple[_Conflict, ...], Field(max_length=_MAX_EVENTS)]
    state: Digest


def _state(db, account, *, before_fills=()):
    # Compare derived rows as well as the inputs. In particular a missing
    # UNKNOWN row must not be silently recreated from the plan.
    rows = db.execute("""
        WITH owner AS (SELECT %s::uuid AS id)
        SELECT 'opening', to_jsonb(o)::text FROM roth_sim.openings o WHERE account=(SELECT id FROM owner)
        UNION ALL
        SELECT 'request', (CASE WHEN i.request = ANY(%s::text[]) AND i.outcome='filled'
            AND scale(i.quantity)=9 AND scale(i.gross)=2 AND scale(i.fee)=2 THEN
            to_jsonb(i) || '{"outcome":"unknown","broker":null,"quantity":null,
                            "gross":null,"fee":null,"filled":null}'::jsonb
            ELSE to_jsonb(i) END)::text
        FROM roth_sim.intents i WHERE account=(SELECT id FROM owner)
        UNION ALL
        SELECT 'clock', to_jsonb(c)::text FROM roth_sim.clocks c JOIN roth_sim.intents USING (request)
            WHERE account=(SELECT id FROM owner)
        UNION ALL
        SELECT 'recovery', to_jsonb(r)::text FROM roth_sim.recoveries r WHERE account=(SELECT id FROM owner)
        UNION ALL
        SELECT 'activity', to_jsonb(a)::text FROM roth_sim.activities a WHERE account=(SELECT id FROM owner)
    """, (account, list(before_fills))).fetchall()
    return sha256(canonical_json(sorted(rows))).hexdigest()


def _build(db, account, *, before_fills=()) -> tuple[_Image, bytes]:
    history = db.execute("""
        SELECT event::text FROM roth_sim.history WHERE account=%s ORDER BY sequence LIMIT %s
    """, (account, _MAX_EVENTS + 1)).fetchall()
    incidents = db.execute("""
        SELECT id, request, (evidence->'receipt')::text, evidence->>'duplicate_of', evidence->'external', review
        FROM roth_sim.conflicts JOIN roth_sim.intents USING(request)
        WHERE account=%s ORDER BY id LIMIT %s
    """, (account, _MAX_EVENTS + 1)).fetchall()
    _require(0 < len(history) <= _MAX_EVENTS and len(incidents) <= _MAX_EVENTS
             and sum(len(raw) for raw, in history) <= _LIMIT)
    conflicts = []
    for identifier, request, raw, other, external, review in incidents:
        receipt = Receipt.model_validate_json(raw)
        _require(receipt.request == request and not (external and other))
        conflicts.append(_Conflict(id=identifier, receipt=receipt, duplicate_of=other, external=external, review=review))
    image = _Image(version="held-roth-simulation/3", account=account,
                   history=tuple(_EVENT.validate_json(raw) for raw, in history),
                   conflicts=tuple(conflicts), state=_state(db, account, before_fills=before_fills))
    prior = None
    for event in image.history:
        if isinstance(event, Stage):
            _require(event.plan.account == account)
            if event.quiet is not None:
                _require(prior is not None)
                journal._verify_quiet(event, prior)
            elif not event.requests:
                # Removing the quiet proof must not turn a late observation into an ordinary claim.
                _require(journal.evaluate(event.plan, event.evidence, event.issued).stage == "idle")
            prior = event.plan
    data = canonical_json(image.model_dump(mode="json"))
    _require(len(data) <= _LIMIT)
    return image, data


def _capture(db, account):
    return _build(db, account)[1]


def capture(db, account: UUID) -> bytes:
    """Supply the returned bytes and an independent digest via separate test inputs."""
    with journal._write(db, account):
        return _capture(db, account)


def _match(intent, issued, receipt, *, daily=False):
    _require(receipt.request == intent.request)
    return journal._receipt(intent, issued, receipt.outcome, receipt.broker, receipt.quantity, receipt.gross,
                            receipt.fee, receipt.filled, receipt.clock, daily=daily)


def restore(db, account: UUID, data: bytes, digest: str):
    """Re-evaluate the account in an empty disposable schema. It can never issue another claim."""
    _require(type(data) is bytes and 0 < len(data) <= _LIMIT and type(digest) is str
             and sha256(data).hexdigest() == digest)
    image = _Image.model_validate_json(data)
    _require(image.account == account and canonical_json(image.model_dump(mode="json")) == data)
    with journal._write(db, account):
        _restore_locked(db, account, image, data, digest)


def _restore_locked(db, account, image, data, digest, *, compound=False, daily=False, income_enabled=False):
    # Never attach to an existing writer, even for a different account.
    _require(not income_enabled or compound and daily)
    db.execute("LOCK TABLE roth_sim.fence IN ACCESS EXCLUSIVE MODE NOWAIT")
    _require(not db.execute("""
        SELECT 1 FROM roth_sim.fence UNION ALL SELECT 1 FROM roth_sim.openings
        UNION ALL SELECT 1 FROM roth_sim.history
    """).fetchone())
    identities = {}
    for event in image.history:
        if isinstance(event, Stage):
            _require(event.plan.account == account)
            _require(not compound or event.recovery is None)
            _require(event.statement is None or daily and compound and event.quiet is None)
            _require(compound or event.plan.proceeds_policy is None)
            _require(daily or event.plan.stock_return is None)
            _require(compound and daily or event.plan.entry is None)
            if event.quiet is not None:
                _require(compound is True and not daily)
                group = journal._quiet(db, event)
            else:
                group = journal._claim(db, event.plan, event.evidence, event.issued, event.recovery,
                                       statement=event.statement, income_enabled=income_enabled)
            _require(tuple(i.request for i in group) == event.requests)
            identities.update((i.request, i) for i in group)
        else:
            intent = identities.get(event.request)
            _require(intent is not None)
            previous, issued = journal._original(db, intent)
            _require(not daily or event.quantity is None or event.outcome == "filled")
            updated = _match(intent, issued, event, daily=daily)
            _require(journal._compatible(previous, updated))
            journal._save(db, intent, updated, event.clock)
    for conflict in image.conflicts:
        receipt = conflict.receipt
        _require(receipt.request in identities)
        db.execute("""
            INSERT INTO roth_sim.conflicts (id, request, evidence, review)
            OVERRIDING SYSTEM VALUE VALUES (%s,%s,%s,%s)
        """, (conflict.id, receipt.request, journal.Jsonb(dict(
            receipt=receipt.model_dump(mode="json"), duplicate_of=conflict.duplicate_of,
            external=conflict.external)), conflict.review))
    _require(_capture(db, account) == data)
    db.execute("INSERT INTO roth_sim.fence VALUES (%s,%s)", (account, digest))


def verify(db, account, digest, *, results, cash, holdings, pending):
    """Match independent synthetic evidence against every receipt. Never clear a fence or revise a receipt."""
    with journal._write(db, account, lookup_only=True), localcontext() as ctx:
        ctx.prec = 64
        _require(pending is False and type(results) is tuple and type(holdings) is dict
                 and db.execute("SELECT account, digest FROM roth_sim.fence").fetchall() == [(account, digest)]
                 and sha256(_capture(db, account)).hexdigest() == digest
                 and not db.execute("SELECT 1 FROM roth_sim.conflicts WHERE review IS NULL").fetchone())
        confirmed = {r.request: Receipt.model_validate(r) for r in results}
        _require(len(confirmed) == len(results))
        openings = db.execute("""
            SELECT opening, digest, stage, body::text, issued FROM roth_sim.openings
            WHERE account=%s ORDER BY opening
        """, (account,)).fetchall()
        _require(openings)
        for row in openings:
            plan, _, receipts = journal._read(db, account, row[:4])
            for intent, previous in receipts.items():
                result = confirmed.pop(intent.request, None)
                _require(result and previous[0] in ("filled", "canceled", "rejected")
                         and _match(intent, journal._original(db, intent)[1], result) == previous)
        remainder, balances, _, _ = journal._inventory(plan, receipts, row[-1])
        _require(not confirmed and fixed(cash, 2) == remainder and holdings.keys() == balances.keys()
                 and all(fixed(holdings[key], 9) == qty for key, qty in balances.items()))
        return {"matched": True, "held": True, "trading": False}
