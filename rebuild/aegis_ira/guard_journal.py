"""Disposable, synthetic Roth claims only. No DSN handling or execution adapter."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
import re
from uuid import UUID

from psycopg.errors import UniqueViolation
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from stocker_batch.rc1_fractional_funding import HEADROOM_CENTS
from stocker_batch.planning import closing_calendar

from .guard import Evidence, Plan, evaluate, fingerprint


@dataclass(frozen=True)
class Intent:
    request: str
    account: UUID
    opening: date
    asset: UUID
    symbol: str
    side: str
    size: Decimal  # Sale shares or purchase principal after the dollar reserve.


def _require(ok):
    if not ok:
        raise ValueError("Held Roth rehearsal blocked")


@contextmanager
def _write(db, account=None):
    _require(db.autocommit and db.info.transaction_status == TransactionStatus.IDLE
             and re.fullmatch("stocker_offline_test_[a-f0-9]{32}", db.info.dbname))
    with db.transaction():
        db.execute("SET LOCAL synchronous_commit = on")
        if account is not None:
            _require(type(account) is UUID and account.int and db.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 57))", (str(account),)
            ).fetchone() == (True,))
        yield


def initialize(db):
    """Only a new disposable database. Never upgrade or adopt an existing journal."""
    with _write(db):
        _require(not db.execute("""
            SELECT 1 FROM pg_namespace
            WHERE nspname NOT IN ('public','information_schema') AND nspname !~ '^pg_'
            UNION ALL SELECT 1 FROM pg_class WHERE relnamespace = 'public'::regnamespace
        """).fetchone())
        db.execute("CREATE SCHEMA roth_sim")
        db.execute("""
            CREATE TABLE roth_sim.openings (
                account uuid NOT NULL, opening date NOT NULL, digest text NOT NULL,
                stage text NOT NULL CHECK (stage IN ('sell','rotation','buy','idle')),
                body jsonb NOT NULL,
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


def _intents(plan, digest, side):
    headroom = Decimal(HEADROOM_CENTS).scaleb(-2)
    for line in plan.lines:
        if (side == "sell" and line.sell) or (side == "buy" and line.buy):
            key = f"roth-simulation/1/{digest}/{side}/{line.asset}"
            yield Intent(sha256(key.encode("ascii")).hexdigest(), plan.account, plan.opening,
                         line.asset, line.symbol, side, line.sell if side == "sell" else line.buy - headroom)


def _read(db, account, row):
    day, digest, stage, raw = row
    plan = Plan.model_validate_json(raw)
    _require(plan.account == account and plan.opening == day and digest == fingerprint(plan))
    sales = tuple(_intents(plan, digest, "sell"))
    buys = tuple(_intents(plan, digest, "buy"))
    _require(stage in (("rotation", "buy") if sales and buys else
                       ("sell",) if sales else ("buy",) if buys else ("idle",)))
    expected = sales if stage == "rotation" else sales + buys
    rows = db.execute("""
        SELECT request, asset, symbol, side, size, outcome, broker, quantity, gross, fee, filled
        FROM roth_sim.intents WHERE account=%s AND opening=%s
    """, (account, day)).fetchall()
    receipts = {Intent(r[0], account, day, *r[1:5]): r[5:] for r in rows}
    _require(receipts.keys() == set(expected))
    return plan, expected, receipts


def lookup(db, plan: Plan) -> tuple[Intent, ...]:
    """Recover the exact committed identities by pinned plan after a lost claim response."""
    with _write(db, plan.account), localcontext() as ctx:
        ctx.prec = 64
        row = db.execute("""
            SELECT opening, digest, stage, body::text FROM roth_sim.openings
            WHERE account=%s AND opening=%s
        """, (plan.account, plan.opening)).fetchone()
        _require(row and row[1] == fingerprint(plan))
        return _read(db, plan.account, row)[1]


def _continuity(plan, prior, receipts):
    cash = prior.cash
    balances = {(line.asset, line.symbol): line.start - line.sell for line in prior.lines if line.start > line.sell}
    for intent, (_, _, qty, gross, fee, _) in receipts.items():
        if intent.side == "sell":
            cash += gross - fee
        else:
            cash -= gross + fee
            key = intent.asset, intent.symbol
            balances[key] = balances.get(key, Decimal(0)) + qty
    _require(cash == plan.cash and balances == {(i.asset, i.symbol): i.start for i in plan.lines if i.start})


def _advance(db, plan, digest, evidence, side):
    latest = db.execute("""
        SELECT opening, digest, stage, body::text FROM roth_sim.openings
        WHERE account=%s ORDER BY opening DESC LIMIT 1
    """, (plan.account,)).fetchone()
    has_sales = any(line.sell for line in plan.lines)
    if latest:
        day, saved, stage, _ = latest
        prior, _, receipts = _read(db, plan.account, latest)
        _require(all(r[0] == "filled" for r in receipts.values()))
        if day == plan.opening:
            _require(stage == "rotation" and digest == saved and side == "buy")
            posted = {s.asset: (s.broker, s.quantity, s.gross, s.fee, s.filled) for s in evidence.sales}
            _require(posted == {intent.asset: r[1:] for intent, r in receipts.items()})
            db.execute("""
                UPDATE roth_sim.openings SET stage='buy' WHERE account=%s AND opening=%s
            """, (plan.account, day))
            return
        _require(day == plan.close and stage != "rotation")
        _continuity(plan, prior, receipts)
    # A favorable posted snapshot by itself cannot skip a missing sale claim.
    _require(not evidence.sales and ((side == "sell") == has_sales))
    stage = "rotation" if has_sales and any(line.buy for line in plan.lines) else side
    db.execute("INSERT INTO roth_sim.openings VALUES (%s,%s,%s,%s,%s)",
               (plan.account, plan.opening, digest, stage, Jsonb(plan.model_dump(mode="json"))))


def claim(db, plan: Plan, evidence: Evidence, now: datetime) -> tuple[Intent, ...]:
    """Commit the complete stage as UNKNOWN before returning its synthetic identities."""
    with _write(db, plan.account), localcontext() as ctx:
        ctx.prec = 64
        decision = evaluate(plan, evidence, now)
        side = decision.stage
        _require(side in ("sell", "buy", "idle"))
        digest = fingerprint(plan)
        group = tuple(_intents(plan, digest, side))
        _require(bool(group) == (side != "idle"))
        _advance(db, plan, digest, evidence, side)
        for i in group:
            db.execute("""
                INSERT INTO roth_sim.intents (request, account, opening, asset, symbol, side, size, issued)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            """, (i.request, i.account, i.opening, i.asset, i.symbol, i.side, i.size, now))
    return group


def _valid(value, places):
    return (type(value) is Decimal and value.is_finite() and 0 <= value < 10**(10 if places == 9 else 16)
            and value.as_tuple().exponent >= -places)


def reconcile(db, intent: Intent, outcome: str, *, broker: UUID | None = None,
              quantity: Decimal | None = None, gross: Decimal | None = None,
              fee: Decimal | None = None, filled: datetime | None = None) -> str:
    """Record cumulative simulated evidence for exactly one original identity."""
    _require(type(intent) is Intent and type(intent.request) is str and type(intent.size) is Decimal
             and intent.size.is_finite() and type(intent.asset) is UUID and type(intent.symbol) is str
             and type(intent.opening) is date and type(intent.side) is str and type(outcome) is str
             and outcome in ("unknown", "partial", "filled", "rejected", "canceled"))
    with _write(db, intent.account):
        row = db.execute("""
            SELECT account, opening, asset, symbol, side, size, outcome, broker, quantity, gross, fee, filled, issued
            FROM roth_sim.intents WHERE request=%s FOR UPDATE
        """, (intent.request,)).fetchone()
        _require(row and Intent(intent.request, *row[:6]) == intent)
        old, assigned, shares, principal, costs, last, issued = row[6:]
        if outcome == "unknown":
            _require(broker is quantity is gross is fee is filled is None)
            return old
        _require(type(broker) is UUID and broker.int and assigned in (None, broker))
        if outcome in ("rejected", "canceled"):
            _require(quantity is gross is fee is filled is None and old != "partial")
        else:
            _require(_valid(quantity, 9) and quantity and _valid(gross, 2) and gross
                     and _valid(fee, 2) and fee < gross)
            if intent.side == "buy":
                _require(fee == 0)
            volume = quantity if intent.side == "sell" else gross
            _require(volume == intent.size if outcome == "filled" else volume < intent.size)
            # Execution of a previously claimed intent can be observed after the dispatch cutoff.
            end = closing_calendar(intent.opening).session_close(intent.opening).to_pydatetime()
            _require(type(filled) is datetime and filled.utcoffset() == timedelta(0)
                     and issued <= filled <= end)
        if row[6:-1] == (outcome, broker, quantity, gross, fee, filled):
            return old
        _require(old == "unknown" or (old == "partial" and quantity > shares
                                      and gross > principal and fee >= costs and filled >= last))
        try:
            db.execute("""
                UPDATE roth_sim.intents SET outcome=%s, broker=%s, quantity=%s, gross=%s, fee=%s, filled=%s
                WHERE request=%s
            """, (outcome, broker, quantity, gross, fee, filled, intent.request))
        except UniqueViolation:
            raise ValueError("Duplicate simulated order") from None
    return outcome
