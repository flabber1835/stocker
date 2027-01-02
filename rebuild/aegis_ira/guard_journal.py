"""Disposable, synthetic Roth claims only. No DSN handling or execution adapter."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field
from psycopg.errors import UniqueViolation
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from stocker_batch.postgres import canonical_json
from stocker_batch.rc1_fractional_funding import HEADROOM_CENTS
from stocker_batch.planning import closing_calendar

from . import guard
from .daily_statement import Statement
from .guard import Digest, Evidence, Money, Plan, Record, Shares, evaluate, fingerprint, fixed


@dataclass(frozen=True)
class Intent:
    request: str
    account: UUID
    opening: date
    asset: UUID
    symbol: str
    side: str
    size: Decimal  # Sale shares or purchase principal after the dollar reserve.


class Correlation(Record):
    request: Digest
    broker: UUID
    accepted: datetime  # Broker clock, like the accompanying raw fill.
    offset_us: Annotated[int, Field(ge=-2_000_000, le=2_000_000)]  # local minus broker
    received: datetime  # Local clock
    proof: Digest


class Activity(Record):
    identity: UUID
    effective: datetime
    kind: Literal["dividend", "fee", "fee_refund", "cash_in_lieu", "split"]
    amount: Money
    asset: UUID | None = None
    numerator: Annotated[int, Field(gt=0, le=10**9)] = 1
    denominator: Annotated[int, Field(gt=0, le=10**9)] = 1


class Recovery(Record):
    previous: Digest
    current: Digest
    proof: Digest
    cash: Money
    settled: Money
    activities: Annotated[tuple[Activity, ...], Field(max_length=500)]


class Quiet(Record):
    """The two all-status sweeps were empty. Raw account responses stay private."""
    prior: Digest
    anchor: Digest
    shared: Digest
    inputs: Digest
    issuers: Digest
    first: tuple[datetime, datetime]
    second: tuple[datetime, datetime]
    received: datetime
    binding: Digest


class Stage(Record):
    kind: Literal["stage"] = "stage"
    plan: Plan
    evidence: Evidence
    issued: datetime
    recovery: Recovery | None
    requests: tuple[Digest, ...]
    quiet: Quiet | None = Field(default=None, exclude_if=lambda value: value is None)
    statement: Statement | None = Field(default=None, exclude_if=lambda value: value is None)


class Receipt(Record):
    kind: Literal["receipt"] = "receipt"
    request: Digest
    outcome: Literal["partial", "filled", "rejected", "canceled"]
    broker: UUID
    quantity: Shares | None = None
    gross: Money | None = None
    fee: Money | None = None
    filled: datetime | None = None
    clock: Correlation | None = None


def _require(ok):
    if not ok:
        raise ValueError("Held Roth rehearsal blocked")


@contextmanager
def _write(db, account=None, *, lookup_only=False):
    _require(db.autocommit and db.info.transaction_status == TransactionStatus.IDLE
             and re.fullmatch("stocker_offline_test_[a-f0-9]{32}", db.info.dbname))
    with db.transaction():
        # An older connection default (e.g. REPEATABLE READ) must not pin a
        # pre-restore snapshot while looking up the per-account lock.
        db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        db.execute("SET LOCAL synchronous_commit = on")
        db.execute("SET LOCAL TIME ZONE 'UTC'")
        if account is not None:
            _require(type(account) is UUID and account.int and db.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 57))", (str(account),)
            ).fetchone() == (True,))
            # An older disposable schema cannot prove that it has a history.
            _require(db.execute("SELECT to_regclass('roth_sim.fence') IS NOT NULL").fetchone() == (True,))
            if not lookup_only:
                db.execute("LOCK TABLE roth_sim.fence IN ACCESS SHARE MODE NOWAIT")
                _require(not db.execute("SELECT 1 FROM roth_sim.fence").fetchone())
        yield


def initialize(db):
    """Only a new disposable database. Never upgrade or adopt an existing journal."""
    with _write(db):
        _create(db)


def _create(db):
    _require(not db.execute("""
        SELECT 1 FROM pg_namespace
        WHERE nspname NOT IN ('public','information_schema') AND nspname !~ '^pg_'
        UNION ALL SELECT 1 FROM pg_class WHERE relnamespace = 'public'::regnamespace
    """).fetchone())
    db.execute("CREATE SCHEMA roth_sim")
    db.execute("CREATE TABLE roth_sim.fence (account uuid PRIMARY KEY, digest text NOT NULL)")
    db.execute("""
        CREATE TABLE roth_sim.history (
            sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            account uuid NOT NULL, event jsonb NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE roth_sim.openings (
            account uuid NOT NULL, opening date NOT NULL, digest text NOT NULL,
            stage text NOT NULL CHECK (stage IN ('sell','rotation','buy','idle')),
            body jsonb NOT NULL, issued timestamptz NOT NULL,
            PRIMARY KEY (account, opening)
        )
    """)
    db.execute("""
        CREATE TABLE roth_sim.intents (
            request text PRIMARY KEY, account uuid NOT NULL, opening date NOT NULL,
            asset uuid NOT NULL, symbol text NOT NULL, side text NOT NULL, size numeric NOT NULL,
            issued timestamptz NOT NULL, filled timestamptz, outcome text NOT NULL DEFAULT 'unknown'
                CHECK (outcome IN ('unknown','partial','filled','rejected','canceled')),
            broker uuid UNIQUE, quantity numeric, gross numeric, fee numeric,
            UNIQUE(account, opening, asset), UNIQUE(account, opening, symbol),
            FOREIGN KEY (account, opening) REFERENCES roth_sim.openings
        )
    """)
    db.execute("""
        CREATE TABLE roth_sim.conflicts (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            request text NOT NULL REFERENCES roth_sim.intents,
            evidence jsonb NOT NULL, review text UNIQUE
        )
    """)
    db.execute("""
        CREATE TABLE roth_sim.clocks (
            proof text PRIMARY KEY, request text NOT NULL REFERENCES roth_sim.intents,
            raw_fill timestamptz NOT NULL, body jsonb NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE roth_sim.recoveries (
            proof text PRIMARY KEY, account uuid NOT NULL, opening date NOT NULL, body jsonb NOT NULL,
            UNIQUE(account, opening), FOREIGN KEY (account, opening) REFERENCES roth_sim.openings
        )
    """)
    db.execute("""
        CREATE TABLE roth_sim.activities (
            account uuid NOT NULL, identity uuid NOT NULL,
            proof text NOT NULL REFERENCES roth_sim.recoveries, PRIMARY KEY (account, identity)
        )
    """)


def _intents(plan, digest, side, *, sales=()):
    headroom = Decimal(HEADROOM_CENTS).scaleb(-2)
    budgets = None
    if side == "buy" and plan.proceeds_policy:
        _require(len(sales) == len({s.asset for s in sales}) == len({s.broker for s in sales})
                 and all(s.broker.int and s.gross > s.fee for s in sales)
                 and {s.asset: s.quantity for s in sales} == {l.asset: l.sell for l in plan.lines if l.sell})
        with localcontext() as ctx:
            ctx.prec = 64
            net = sum((s.gross - s.fee for s in sales), guard.ZERO)
            budgets = guard.purchase_budgets(plan, net)
            _require(budgets and all(value >= 2 for value in budgets.values()))
    for line in plan.lines:
        if (side == "sell" and line.sell) or (side == "buy" and line.buy):
            key = f"roth-simulation/1/{digest}/{side}/{line.asset}"
            size = line.sell if side == "sell" else line.buy - headroom
            if budgets is not None:
                size = budgets[line.symbol] - headroom
                key += f"/{plan.proceeds_policy}/{net:.2f}/{size:.2f}"
            yield Intent(sha256(key.encode("ascii")).hexdigest(), plan.account, plan.opening,
                         line.asset, line.symbol, side, size)


def _commands(plan, digest, receipts, *, selling=False):
    """Reconstruct a committed group without trusting the purchase rows."""
    exits = tuple(_intents(plan, digest, "sell"))
    if selling:
        return exits
    sales = []
    if plan.proceeds_policy:
        for command in exits:
            row = receipts.get(command)
            _require(row and row[0] == "filled")
            sales.append(guard.Sale(asset=command.asset, broker=row[1], quantity=row[2],
                                    gross=row[3], fee=row[4], filled=row[5]))
    return exits + tuple(_intents(plan, digest, "buy", sales=sales))


def _read(db, account, row):
    day, digest, stage, raw = row
    plan = Plan.model_validate_json(raw)
    _require(plan.account == account and plan.opening == day and digest == fingerprint(plan))
    sales = any(line.sell for line in plan.lines)
    buys = any(line.buy for line in plan.lines)
    _require(stage in (("rotation", "buy") if sales and buys else
                       ("sell",) if sales else ("buy",) if buys else ("idle",)))
    rows = db.execute("""
        SELECT request, asset, symbol, side, size, outcome, broker, quantity, gross, fee, filled
        FROM roth_sim.intents WHERE account=%s AND opening=%s
    """, (account, day)).fetchall()
    receipts = {Intent(r[0], account, day, *r[1:5]): r[5:] for r in rows}
    expected = _commands(plan, digest, receipts, selling=stage == "rotation")
    _require(receipts.keys() == set(expected))
    return plan, expected, receipts


def lookup(db, plan: Plan) -> tuple[Intent, ...]:
    """Recover the exact committed identities by pinned plan after a lost claim response."""
    with _write(db, plan.account, lookup_only=True), localcontext() as ctx:
        ctx.prec = 64
        row = db.execute("""
            SELECT opening, digest, stage, body::text FROM roth_sim.openings
            WHERE account=%s AND opening=%s
        """, (plan.account, plan.opening)).fetchone()
        _require(row and row[1] == fingerprint(plan))
        return _read(db, plan.account, row)[1]


def _adjust(cash, balances, activities, previous, observed):
    for event in activities:
        _require(event.identity.int and event.effective.utcoffset() == timedelta(0)
                 and previous <= event.effective <= observed)
        previous = event.effective
        if event.kind == "split":
            _require(event.amount == 0 and event.numerator != event.denominator)
            key = next((pair for pair in balances if pair[0] == event.asset), None)
            _require(key is not None)
            units = Fraction(balances[key]) * 10**9 * event.numerator / event.denominator
            _require(units.denominator == 1 and 0 < units < 10**19)
            balances[key] = Decimal(units.numerator).scaleb(-9)
        else:
            _require(event.asset is None and event.amount > 0 and event.numerator == event.denominator == 1)
            cash += -event.amount if event.kind == "fee" else event.amount
            _require(cash >= 0)
    return cash


def _inventory(prior, receipts, previous):
    cash = prior.cash
    balances = {(line.asset, line.symbol): line.start for line in prior.lines if line.start}
    complete = True
    for intent, (status, _, qty, gross, fee, filled) in receipts.items():
        _require(status in ("filled", "canceled", "rejected"))
        complete = complete and status == "filled"
        if not qty:
            _require(status != "filled" and gross is fee is filled is None)
            continue
        previous = max(previous, filled)
        key = intent.asset, intent.symbol
        if intent.side == "sell":
            cash += gross - fee
            balances[key] -= qty
            _require(balances[key] >= 0)
            if not balances[key]:
                del balances[key]
        else:
            cash -= gross + fee
            balances[key] = balances.get(key, Decimal(0)) + qty
    return cash, balances, previous, complete


def _continuity(db, plan, evidence, prior, stage, receipts, recovery, issued, *, income):
    cash, balances, previous, complete = _inventory(prior, receipts, issued)
    complete = complete and stage != "rotation" and prior.opening == plan.close
    if recovery is None:
        _require(complete)
        if income is not None:
            # Only the adjacent opening consumes this day's postings. Receipts stay unchanged.
            credit = income.credit
            cash += credit
            _require(credit >= 0 and income.cash == cash and income.power == plan.power == prior.power + cash - prior.cash)
    else:
        _require(income is None)
        review = Recovery.model_validate(recovery)
        _require(int(review.proof, 16) and prior.opening <= plan.close and
                 review.previous == fingerprint(prior) and review.current == fingerprint(plan)
                 and review.settled == review.cash == plan.settled == plan.cash
                 and (not complete or review.activities))
        cash = _adjust(cash, balances, review.activities, previous, evidence.observed)
        db.execute("INSERT INTO roth_sim.recoveries VALUES (%s,%s,%s,%s)",
                   (review.proof, prior.account, prior.opening, Jsonb(review.model_dump(mode="json"))))
        for event in review.activities:
            db.execute("INSERT INTO roth_sim.activities VALUES (%s,%s,%s)",
                       (prior.account, event.identity, review.proof))
    _require(cash == plan.cash and balances == {(i.asset, i.symbol): i.start for i in plan.lines if i.start})


def _sales_match(evidence, receipts):
    posted = {s.asset: (s.broker, s.quantity, s.gross, s.fee, s.filled) for s in evidence.sales}
    return (len(posted) == len(evidence.sales) == len(receipts)
            and posted == {intent.asset: r[1:] for intent, r in receipts.items()})


def _posted_sales(evidence, receipts):
    _require(_sales_match(evidence, receipts))


def _advance(db, plan, digest, evidence, side, recovery, now, *, statement=None, income_enabled=False):
    _require(not db.execute("""
        SELECT 1 FROM roth_sim.conflicts JOIN roth_sim.intents USING (request)
        WHERE account=%s AND review IS NULL LIMIT 1
    """, (plan.account,)).fetchone())
    latest = db.execute("""
        SELECT opening, digest, stage, body::text, issued FROM roth_sim.openings
        WHERE account=%s ORDER BY opening DESC LIMIT 1
    """, (plan.account,)).fetchone()
    has_sales = any(line.sell for line in plan.lines)
    if latest:
        day, saved, stage, _, issued = latest
        prior, _, receipts = _read(db, plan.account, latest[:4])
        _require(not db.execute("""
            SELECT 1 FROM roth_sim.clocks c JOIN roth_sim.intents i USING (request)
            WHERE i.account=%s AND i.opening=%s AND
                  ((c.body->>'received')::timestamptz <= %s) IS NOT TRUE LIMIT 1
        """, (plan.account, day, evidence.observed)).fetchone())
        if day == plan.opening:
            _require(statement is None and recovery is None and stage == "rotation" and digest == saved and side == "buy"
                     and all(r[0] == "filled" for r in receipts.values()))
            _posted_sales(evidence, receipts)
            db.execute("""
                UPDATE roth_sim.openings SET stage='buy', issued=%s WHERE account=%s AND opening=%s
            """, (now, plan.account, day))
            return
        _require(day <= plan.close)
        if plan.defensive_bill:
            _require(day == plan.close and prior.exposure > plan.exposure)
        if plan.stock_return:
            _require(day == plan.close and prior.exposure in (guard.ZERO, Decimal("0.55"))
                     and prior.exposure < plan.exposure)
        if plan.entry:
            _require(day == plan.close and prior.exposure == plan.exposure and recovery is None)
        income = statement.income if statement is not None else None
        _require((income is not None) == income_enabled)
        _continuity(db, plan, evidence, prior, stage, receipts, recovery, issued, income=income)
    else:
        _require(statement is None and recovery is None and plan.proceeds_policy is None and plan.entry is None)
    # A favorable posted snapshot by itself cannot skip a missing sale claim.
    _require(not evidence.sales and ((side == "sell") == has_sales))
    stage = "rotation" if has_sales and any(line.buy for line in plan.lines) else side
    db.execute("INSERT INTO roth_sim.openings VALUES (%s,%s,%s,%s,%s,%s)",
               (plan.account, plan.opening, digest, stage, Jsonb(plan.model_dump(mode="json")), now))


def _append(db, account, event):
    db.execute("INSERT INTO roth_sim.history (account, event) VALUES (%s,%s)",
               (account, Jsonb(event.model_dump(mode="json"))))


def _quiet_binding(event):
    body = event.model_dump(mode="json", exclude={"quiet": {"binding"}})
    return sha256(b"held-roth-quiet/1\0" + canonical_json(body)).hexdigest()


def _quiet_stage(plan, evidence, issued, *, prior, anchor, shared, inputs, issuers, first, second, received):
    proof = Quiet(prior=fingerprint(prior), anchor=anchor, shared=shared, inputs=inputs, issuers=issuers,
                  first=first, second=second, received=received, binding="0" * 64)
    stage = Stage(plan=plan, evidence=evidence, issued=issued, requests=(), recovery=None, quiet=proof)
    bound = proof.model_copy(update={"binding": _quiet_binding(stage)})
    event = stage.model_copy(update={"quiet": bound})
    _verify_quiet(event, prior)
    return event


def _quiet_prior(plan, proof, prior):
    prior = Plan.model_validate(prior)
    _require(proof.prior == fingerprint(prior) and int(prior.lineage, 16) and prior.lineage != plan.lineage
             and prior.account == plan.account and prior.opening == plan.close
             and prior.exposure == plan.exposure and prior.reuse_posted == plan.reuse_posted
             and prior.commitments == 0 and plan.power == prior.power + plan.cash - prior.cash)
    # The previous plan determines the assets and purchase debits. For sales,
    # _advance also requires exact proceeds, fees and positions from all receipts.
    assets = {(line.asset, line.symbol): line for line in prior.lines if line.start > line.sell or line.buy}
    _require(assets.keys() == {(line.asset, line.symbol) for line in plan.lines})
    for line in plan.lines:
        old = assets[line.asset, line.symbol]
        retained = old.start - old.sell
        _require(line.start > retained if old.buy else line.start == retained)
    # A defensive BIL ceiling is only an upper bound on the debit. Continuity
    # separately proves the exact cash and inventory from completed receipts.
    headroom = Decimal(HEADROOM_CENTS).scaleb(-2)
    before_sales = prior.cash - sum(line.buy - headroom for line in prior.lines if line.buy)
    _require(plan.cash > before_sales if any(line.sell for line in prior.lines) else plan.cash == before_sales)


def _verify_quiet(event, prior=None):
    """Validate an actual post-cutoff observation. No placement-window exceptions."""
    event = Stage.model_validate(event)
    p, e, q = event.plan, event.evidence, event.quiet
    _require(q and not event.requests and event.recovery is event.statement is None and not e.sales and e.market_open
             and p.commitments == e.commitments == p.settled == e.settled == 0
             and all(line.start > 0 and line.buy == line.sell == 0 for line in p.lines)
             and all(int(value, 16) for value in (q.prior, q.anchor, q.shared, q.inputs, q.issuers))
             and q.binding == _quiet_binding(event))
    try:
        with localcontext() as ctx:
            ctx.prec = 64
            guard._preflight(p, e)
            _, cutoff = guard.opening_window(p.close, p.opening)
            close = closing_calendar(p.close).session_close(p.opening).to_pydatetime()
            _require(all(guard._utc(t) for t in (e.observed, *q.first, *q.second, q.received, event.issued))
                     and cutoff <= e.observed <= q.first[0] < q.first[1] <= q.second[0] < q.second[1]
                     <= q.received <= event.issued < close
                     and all(guard._utc(h.observed) and cutoff <= h.observed <= e.observed
                             and event.issued - h.observed <= guard.EVIDENCE_AGE for h in e.inventory))
            _require(guard._group(p, e, *guard._inventory(p, e, cutoff)) == "idle")
            if prior is not None:
                _quiet_prior(p, q, prior)
    except guard._Hold:
        raise ValueError("Held Roth rehearsal blocked") from None


def _quiet(db, event):
    """Append only an idle continuation in the caller's confirmation transaction."""
    with localcontext() as ctx:
        ctx.prec = 64
        event = Stage.model_validate(event)
        plan = event.plan
        row = db.execute("""
            SELECT body::text FROM roth_sim.openings WHERE account=%s ORDER BY opening DESC LIMIT 1
        """, (plan.account,)).fetchone()
        _require(row)
        _verify_quiet(event, Plan.model_validate_json(row[0]))
        _advance(db, plan, fingerprint(plan), event.evidence, "idle", None, event.issued)
        _append(db, plan.account, event)
        return ()


def claim(db, plan: Plan, evidence: Evidence, now: datetime, *, recovery: Recovery | None = None) -> tuple[Intent, ...]:
    """Commit the complete stage as UNKNOWN before returning its synthetic identities."""
    _require(plan.proceeds_policy is None and plan.entry is None)
    with _write(db, plan.account):
        return _claim(db, plan, evidence, now, recovery)


def _claim(db, plan, evidence, now, recovery, *, statement=None, income_enabled=False):
    with localcontext() as ctx:
        ctx.prec = 64
        plan = Plan.model_validate(plan)
        evidence = Evidence.model_validate(evidence)
        decision = evaluate(plan, evidence, now)
        side = decision.stage
        _require(side in ("sell", "buy", "idle"))
        digest = fingerprint(plan)
        group = tuple(_intents(plan, digest, side, sales=evidence.sales))
        _require(bool(group) == (side != "idle"))
        try:
            _advance(db, plan, digest, evidence, side, recovery, now,
                     statement=statement, income_enabled=income_enabled)
        except UniqueViolation:
            raise ValueError("Reused simulated recovery evidence") from None
        if statement is not None:
            pin = sha256(canonical_json(statement.model_dump(mode="json"))).hexdigest()
            _require(db.execute("""
                UPDATE roth_sim.openings SET statement_hash=%s
                WHERE account=%s AND opening=%s AND statement_hash IS NULL
            """, (pin, plan.account, plan.opening)).rowcount == 1)
        for i in group:
            db.execute("""
                INSERT INTO roth_sim.intents (request, account, opening, asset, symbol, side, size, issued)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            """, (i.request, i.account, i.opening, i.asset, i.symbol, i.side, i.size, now))
        _append(db, plan.account, Stage(plan=plan, evidence=evidence, issued=now,
                                      recovery=recovery, requests=tuple(i.request for i in group), statement=statement))
    return group


def _original(db, intent, *, read_only_probe=False):
    _require(type(intent) is Intent and type(intent.request) is str and type(intent.size) is Decimal
             and intent.size.is_finite() and type(intent.asset) is UUID and type(intent.symbol) is str
             and type(intent.opening) is date and type(intent.side) is str)
    query = """
        SELECT account, opening, asset, symbol, side, size, outcome, broker, quantity, gross, fee, filled, issued
        FROM roth_sim.intents WHERE request=%s
    """
    row = db.execute(query if read_only_probe else query + " FOR UPDATE", (intent.request,)).fetchone()
    _require(row and Intent(intent.request, *row[:6]) == intent)
    return row[6:-1], row[-1]


def _reported(intent, issued, outcome, broker, quantity, gross, fee, filled, clock):
    _require(type(broker) is UUID and broker.int and type(outcome) is str
             and outcome in ("partial", "filled", "rejected", "canceled"))
    if outcome == "rejected" or outcome == "canceled" and quantity is None:
        _require(quantity is gross is fee is filled is clock is None)
    else:
        quantity, gross, fee = fixed(quantity, 9), fixed(gross, 2), fixed(fee, 2)
        _require(0 < quantity < 10**10 and 0 <= fee < gross < 10**16)
        _require(type(filled) is datetime and filled.utcoffset() == timedelta(0))
        if clock is not None:
            _require(clock.request == intent.request and clock.broker == broker and int(clock.proof, 16)
                     and clock.accepted.utcoffset() == clock.received.utcoffset() == timedelta(0))
            offset = timedelta(microseconds=clock.offset_us)
            filled += offset
            _require(issued <= clock.accepted + offset <= filled <= clock.received)
        # The cutoff limits dispatch. Fills can still be reported after that cutoff.
        end = closing_calendar(intent.opening).session_close(intent.opening).to_pydatetime()
        _require(issued <= filled <= end)
    return outcome, broker, quantity, gross, fee, filled


def _within_intent(intent, event, *, daily=False):
    outcome, _, quantity, gross, fee, _ = event
    if quantity is None:
        return True
    volume = quantity if intent.side == "sell" else gross
    allowance = Decimal(HEADROOM_CENTS).scaleb(-2) if daily else guard.ZERO
    return (intent.side == "sell" or fee <= allowance) and (
        volume == intent.size if outcome == "filled" else volume < intent.size)


def _receipt(intent, issued, outcome, broker, quantity, gross, fee, filled, clock, *, daily=False):
    event = _reported(intent, issued, outcome, broker, quantity, gross, fee, filled, clock)
    _require(_within_intent(intent, event, daily=daily))
    return event


def _compatible(previous, event):
    old, assigned, shares, principal, costs, last = previous
    outcome, broker, quantity, gross, fee, filled = event
    if old == "unknown":
        return True
    if old != "partial" or assigned != broker or quantity is None:
        return False
    if outcome == "canceled" and event[2:] == previous[2:]:
        return True
    return quantity > shares and gross > principal and fee >= costs and filled >= last


def _freeze(db, request, event, other=None, *, external=False, clock=None):
    # Keep the rejected evidence separate. Never overwrite a known receipt,
    # and never throw until this incident transaction has committed.
    record = dict(receipt=_record(request, event, clock).model_dump(mode="json"), duplicate_of=other, external=external)
    db.execute("INSERT INTO roth_sim.conflicts (request, evidence) VALUES (%s,%s)", (request, Jsonb(record)))


def _record(request, event, clock=None):
    outcome, broker, quantity, gross, fee, filled = event
    if clock:
        filled -= timedelta(microseconds=clock.offset_us)
    return Receipt(request=request, outcome=outcome, broker=broker, quantity=quantity, gross=gross, fee=fee,
                   filled=filled, clock=clock)


def _save(db, intent, event, clock):
    db.execute("""
        UPDATE roth_sim.intents SET outcome=%s, broker=%s, quantity=%s, gross=%s, fee=%s, filled=%s
        WHERE request=%s
    """, (*event, intent.request))
    record = _record(intent.request, event, clock)
    if clock:
        db.execute("INSERT INTO roth_sim.clocks VALUES (%s,%s,%s,%s)",
                   (clock.proof, intent.request, record.filled, Jsonb(clock.model_dump(mode="json"))))
    _append(db, intent.account, record)


def resolve(db, intent: Intent, incident: int, *, proof: str, outcome: str, broker: UUID,
            quantity: Decimal | None = None, gross: Decimal | None = None, fee: Decimal | None = None,
            filled: datetime | None = None):
    """Independent synthetic review of one incident, matching the saved terminal receipt exactly."""
    _require(type(incident) is int and type(proof) is str and re.fullmatch("[0-9a-f]{64}", proof)
             and int(proof, 16) and outcome in ("filled", "rejected", "canceled"))
    with _write(db, intent.account):
        previous, issued = _original(db, intent)
        _require(previous == _receipt(intent, issued, outcome, broker, quantity, gross, fee, filled, None))
        try:
            _require(db.execute("""
                UPDATE roth_sim.conflicts SET review=%s WHERE id=%s AND request=%s AND review IS NULL
            """, (proof, incident, intent.request)).rowcount == 1)
        except UniqueViolation:
            raise ValueError("Reused simulated conflict review") from None


def reconcile(db, intent: Intent, outcome: str, *, broker: UUID | None = None,
              quantity: Decimal | None = None, gross: Decimal | None = None,
              fee: Decimal | None = None, filled: datetime | None = None,
              clock: Correlation | None = None) -> str:
    """Record cumulative synthetic evidence. A contradiction commits a durable hold."""
    conflict = None
    with _write(db, intent.account):
        previous, issued = _original(db, intent)
        if outcome == "unknown":
            _require(type(outcome) is str and broker is quantity is gross is fee is filled is clock is None)
            return previous[0]
        correlation = None if clock is None else Correlation.model_validate(clock)
        event = _reported(intent, issued, outcome, broker, quantity, gross, fee, filled, correlation)
        valid = _within_intent(intent, event)
        # Once assigned, a complete but out-of-bounds report must hold the
        # account even if it would otherwise look like a growing partial.
        _require(valid or previous[1] is not None)
        if event == previous:
            return previous[0]
        if not valid or not _compatible(previous, event):
            _freeze(db, intent.request, event, clock=correlation)
            conflict = "Contradictory simulated result"
        else:
            try:
                # Roll back only the conflicting update. The hold survives.
                with db.transaction():
                    _save(db, intent, event, correlation)
            except UniqueViolation as exc:
                if exc.diag.table_name == "clocks":
                    raise ValueError("Reused simulated clock evidence") from None
                other, account, *saved = db.execute("""
                    SELECT request, account, outcome, broker, quantity, gross, fee, filled
                    FROM roth_sim.intents WHERE broker=%s
                """, (broker,)).fetchone()
                if account == intent.account:
                    _freeze(db, intent.request, event, other, clock=correlation)
                else:
                    _freeze(db, intent.request, event, external=True, clock=correlation)
                    _freeze(db, other, saved, external=True)
                conflict = "Duplicate simulated order"
    if conflict:
        raise ValueError(conflict)
    return outcome
