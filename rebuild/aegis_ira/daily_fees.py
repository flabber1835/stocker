"""Synthetic US NMS account charges under the 2026-12-11 retail schedule only."""
from datetime import date
from decimal import Decimal, ROUND_CEILING, localcontext
from hashlib import sha256
from uuid import UUID

from stocker_batch.postgres import canonical_json

from . import guard


PROTOCOL = "simulated-daily-v1"
_CENT = Decimal("0.01")


class Charges(guard.Record):
    cat: guard.Money
    sec: guard.Money
    taf: guard.Money

    @property
    def total(self):
        return self.cat + self.sec + self.taf


class Accrual(guard.Record):
    account: UUID
    opening: date
    order: UUID
    quantity: guard.Shares
    charges: Charges
    amount: guard.Money  # Increment since the previous confirmed order, never an order fee posting.


def assess(shares: Decimal, sales: Decimal) -> Charges:
    """Compute one daily cumulative ceiling per type, including both sides for CAT."""
    with localcontext() as ctx:
        ctx.prec = 80
        if any(type(v) is not Decimal or not v.is_finite() or v < 0 or v >= 10**18
               or v.as_tuple().exponent < -27 for v in (shares, sales)):
            raise ValueError("Invalid simulated fee basis")
        return Charges(cat=(shares * Decimal("0.000003")).quantize(_CENT, rounding=ROUND_CEILING),
                       sec=(sales * Decimal("0.0000206")).quantize(_CENT, rounding=ROUND_CEILING),
                       taf=guard.ZERO)


def _rotation(ledger, plan, commands, receipts, issued, rows):
    """Reconcile both stage records and the ordered fills before using the sale again."""
    from . import execution as ex, guard_journal as journal
    from .guard_journal import _require

    first, second = (journal.Stage.model_validate_json(row[2]) for row in rows)
    sales = {c: receipts[c] for c in commands if c.side == "sell"}
    _require(all(result[0] == "filled" for result in sales.values()))
    _require(first.requests == tuple(c.request for c in sales)
             and second.requests == tuple(c.request for c in commands if c.side == "buy"))
    _require(first.plan == second.plan == plan and second.issued == issued and rows[1][1] is None
             and first.quiet is second.quiet is None and first.recovery is second.recovery is None
             and guard.evaluate(plan, first.evidence, first.issued).stage == "sell"
             and guard.evaluate(plan, second.evidence, second.issued).stage == "buy")
    history = ledger.execute("""
        SELECT event::text FROM roth_execution.history
        WHERE account=%s AND sequence > %s AND sequence < %s ORDER BY sequence LIMIT %s
    """, (plan.account, rows[0][3], rows[1][3], len(sales) + 1)).fetchall()
    _require(tuple(journal.Receipt.model_validate_json(raw) for raw, in history)
             == tuple(journal._record(c.request, result) for c, result in sales.items()))
    journal._posted_sales(second.evidence, sales)
    ex._check_confirmation(ledger, plan, "rotation", sales, first.issued)
    return {"sell": first.issued, "buy": second.issued}


def check_pin(ledger, binding, plan, stage, commands, receipts, issued):
    """Verify the stage history and return the original claim time for each side."""
    from .guard_journal import Stage, _require

    rows = ledger.execute("""
        SELECT o.statement_hash, h.event->'statement', h.event::text, h.sequence
        FROM roth_execution.openings o
        JOIN roth_execution.history h ON h.account=o.account AND h.event->>'kind'='stage'
            AND h.event->'plan'->>'opening'=%s
        WHERE o.account=%s AND o.opening=%s ORDER BY h.sequence LIMIT 3
    """, (plan.opening.isoformat(), plan.account, plan.opening)).fetchall()
    rotation = stage == "buy" and any(line.sell for line in plan.lines)
    _require(len(rows) == (2 if rotation else 1))
    if rotation:
        times = _rotation(ledger, plan, commands, receipts, issued, rows)
    else:
        claim = Stage.model_validate_json(rows[0][2])
        side = "sell" if stage == "rotation" else stage
        _require(claim.quiet is claim.recovery is None and claim.plan == plan and claim.issued == issued
                 and claim.requests == tuple(c.request for c in commands)
                 and guard.evaluate(plan, claim.evidence, claim.issued).stage == side)
        times = {side: issued}
    pin, raw, _, _ = rows[0]
    if plan.opening == binding.first:
        _require(pin is raw is None)
    else:
        _require(raw is not None and pin == sha256(canonical_json(raw)).hexdigest())
        _require((raw.get("income") is not None) == (binding.income_policy is not None))
    return times


def review(ledger, plan, commands, receipts, *, times=None, incoming=None) -> Charges:
    """Replay in immutable execution order, never SQL row order or ticker sort order."""
    from . import broker
    from .guard_journal import _require

    rows = ledger.execute("""
        SELECT i.request,i.issued,d.seen::text FROM roth_execution.intents i
        JOIN roth_execution.delivery d USING(request)
        WHERE i.account=%s AND i.opening=%s
    """, (plan.account, plan.opening)).fetchall()
    saved = {request: (issued, raw) for request, issued, raw in rows}
    _require(len(rows) == len(saved) == len(commands) and saved.keys() == {c.request for c in commands})
    # An incoming accrual is evaluated only after checking the saved opening.
    _require((incoming is None) != (times is None))
    if times is not None:
        _require(all(saved[c.request][0] == times.get(c.side) for c in commands))
    observations = {key: broker.Observation.model_validate_json(raw) if raw else None
                    for key, (_, raw) in saved.items() if incoming is None or key != incoming[0].request}
    return review_observations(commands, receipts, observations, incoming=incoming)


def review_observations(commands, receipts, observations, *, incoming=None) -> Charges:
    """Walk the sealed command order even when the database returned a different order."""
    from .guard_journal import _require

    shares = sales = guard.ZERO
    previous = assess(shares, sales)
    pending = False
    if incoming is not None:
        _require(incoming[0] in commands)
    for command in commands:
        new = incoming is not None and incoming[0] == command
        seen = incoming[1] if new else observations[command.request]
        result = receipts[command]
        if seen is None or seen.daily is None:
            _require((seen is None or seen.fee is None) and result[2] is None)
            pending = True
            continue
        _require(not pending and seen.status == "filled" and seen.filled and seen.quantity > 0)
        with localcontext() as ctx:
            ctx.prec = 80
            shares += seen.quantity
            if command.side == "sell":
                _require(seen.price is not None and seen.price.as_tuple().exponent >= -18)
                sales += seen.quantity * seen.price
            expected = assess(shares, sales)
            _require(seen.daily == expected and seen.fee == expected.total - previous.total)
        if not new:
            receipt = seen.receipt(command)
            _require(result == ("filled", seen.broker, seen.quantity, receipt.gross, seen.fee, seen.filled))
        previous = expected
    return previous


def settle(ledger, binding, prior, plan, statement, observed, *, used=None):
    """Reconcile a later posting once. Previous cash already reflects accruals."""
    from . import execution as ex

    opening = ex._opening(ledger, binding, prior)
    commands = opening[1]
    last = ex._delivery(ledger, commands[-1]) if commands else None
    if used is None:
        rows = ledger.execute("""
            SELECT event->'statement' FROM roth_execution.history WHERE event ? 'statement'
        """).fetchall()
        used = {item["key"] for (proof,) in rows for item in proof["debits"]}
    verify_settlement(prior, plan, statement, observed, opening, last, used, paired=binding.paired_daily is not None,
                      income_enabled=binding.income_policy is not None)


def verify_settlement(prior, plan, statement, observed, opening, last, used, *, paired, income_enabled=False):
    """Use only the preceding day's checked opening and its own final delivery."""
    from . import daily_statement
    from .guard_journal import _require

    stage, commands, receipts, issued = opening
    _require(plan.power - plan.cash == prior.power - prior.cash)
    _require(stage != "rotation" and all(row[0] == "filled" for row in receipts.values()))
    if commands:
        _require(last and last.request == commands[-1].request and last.seen and last.seen.daily)
        totals = last.seen.daily
    else:
        _require(last is None)
        totals = assess(guard.ZERO, guard.ZERO)
    latest = max((row[5] for row in receipts.values()), default=issued)
    daily_statement.verify(statement, prior, totals, earliest=latest, observed=observed, used=used, paired=paired,
                           income_enabled=income_enabled)
