"""Authenticated synthetic daily dividend evidence, bounded by the original income proof."""
from collections import Counter
from datetime import timedelta
from decimal import ROUND_HALF_EVEN, localcontext
from hashlib import sha256
import json

from stocker_batch import aegis_payments, v3_broker
from stocker_batch.planning import adjacent_sessions, closing_calendar
from stocker_batch.postgres import canonical_json

from . import daily_statement as ds, execution as ex, guard, guard_journal as journal
from . import income, inventory, posted_close as pc, recheck, reentry, vault
from .guard_journal import _require


def terms_of(day):
    return tuple(canonical_json(row.model_dump(mode="json")).decode() for row in day.rows)


def strings(page):
    return tuple(canonical_json(row).decode() for row in sorted(page.rows, key=lambda row: row["id"]))


def session(plan, terms, before, delta):
    held = tuple(income.Holding(line.asset, line.symbol, line.start) for line in plan.lines if line.start)
    return income.Day(plan.opening, held, terms, before, before + delta)


def postings(statement: ds.Statement) -> tuple[inventory.Posting, ...]:
    """Preserve original lexical forms, activity IDs and nanosecond cursors."""
    carry = statement.income
    result = []
    for raw in carry.first:
        row = json.loads(raw)
        income._posting(row, statement.account, carry.first_at, statement.effective)
        _require(row["activity_type"] == "DIV" and canonical_json(row).decode() == raw)
        stamp, remainder = guard.fill_time(row["created_at"])
        result.append(inventory.Posting(
            key=row["id"], kind="DIV", asset=inventory._id(row["asset_id"]),
            created=stamp, created_offset_ns=remainder, digest=inventory._digest(row),
            effective=statement.effective, net=inventory._amount(row["net_amount"]),
            symbol=row["symbol"], order=None, subtype=None))
    _require(tuple(sorted(item.digest for item in result)) == carry.payments)
    return tuple(result)


def prepare(ledger, binding, source, anchor, archive, statement, posted):
    """Use independent close observations before the two-second fresh opening read starts."""
    _require(type(posted) is pc.Inputs and type(statement) is ds.Statement and statement.income is None)
    statement = ds.Statement.model_validate(statement)
    plan = ex._previous(ledger, binding)
    _require(plan is not None)
    image, _ = vault._open(binding, anchor, archive)
    _require(image.halt is None and not image.incidents)
    with ex._locked(posted.cold, binding, fixture=True, readonly=True, probe=True) as cold:
        before = recheck.snapshot(cold)
        _require(ex._previous(cold, binding) == plan
                 and reentry._pinned(cold, binding, plan, source, True) == (anchor, archive))
        receipt, snapshot = pc._compare(ledger, binding, plan, source, anchor, image,
                                        posted.terms, posted.expected, statement,
                                        posted.first, posted.second, posted.pair)
        # The overlapping prior order IDs were already checked. Keep just this day's new fills.
        _, _, fills, _ = ex._opening(ledger, binding, plan)
        orders = {row[1] for row in fills.values()}
        stamps = tuple(ds.FillStamp(key=row.key, order=row.order, digest=row.digest)
                       for row in snapshot.activities if type(row) is inventory.Fill and row.order in orders)
        carry = ds.Carry(
            anchor=receipt.anchor, projection=receipt.projection, fee_hash=receipt.statement_hash,
            terms=terms_of(posted.terms[-1]), first=strings(posted.first.pages[-1]),
            second=strings(posted.second.pages[-1]), first_at=posted.first.observed,
            second_at=posted.second.observed, observed=snapshot.observed, received=posted.pair.clock.received,
            cash=snapshot.cash, power=snapshot.power, activities=len(snapshot.activities),
            payments=tuple(sorted(digest for _, digest in receipt.postings)), fills=stamps)
        statement = ds.Statement.model_validate(statement.model_copy(update={"income": carry}))
        _require(carry.first == carry.second and carry.credit == receipt.credited
                 and {stamp.order for stamp in stamps} == orders)
        postings(statement)
        reentry._unchanged(source, anchor, archive, ((cold, before),))
        return statement


def _closing(event, stage, seen, used):
    plan, side, commands, receipts, issued = stage
    statement = event.statement
    carry = statement.income
    fee_only = statement.model_dump(mode="json", exclude={"income"})
    _require(sha256(canonical_json(fee_only)).hexdigest() == carry.fee_hash)
    cash, _, latest, complete = journal._inventory(plan, receipts, issued)
    _require(complete and side != "rotation" and plan.opening == statement.effective == event.plan.close)
    last = max(latest, seen[commands[-1].request].seen_at) if commands else latest
    calendar = closing_calendar(plan.close)
    close = calendar.session_close(plan.opening).to_pydatetime()
    next_open = calendar.session_open(event.plan.opening).to_pydatetime()
    _require(close <= inventory._utc(carry.first_at) < inventory._utc(carry.second_at)
             <= inventory._utc(carry.observed) < inventory._utc(carry.received) < next_open <= event.evidence.observed
             and carry.received - carry.observed <= guard.EVIDENCE_AGE and last <= carry.observed)
    _require(carry.cash == cash + carry.credit == event.plan.cash and carry.power == event.plan.power
             and carry.power - carry.cash == plan.power - plan.cash)
    _require(all(last <= d.created <= carry.observed for d in statement.debits))
    counts = Counter(f.order for f in carry.fills)
    _require(set(counts) == {r[1] for r in receipts.values()})
    for command in commands:
        order = seen[command.request].seen
        _require(counts[order.broker] >= len(order.partials) + 1)
    for item in (*statement.debits, *carry.fills, *postings(statement)):
        inventory._activity_key(item.key)
        _require(item.key not in used and len(used) < inventory._MAX_IDS)
        used.add(item.key)
        if type(item) is inventory.Posting:
            _require((last, 0) < (item.created, item.created_offset_ns))
    return carry


def verify_history(binding, events, stages, seen):
    """Recompute before any restored ledger can commit. Never use a stored credit total."""
    settled = [e for e in events if isinstance(e, journal.Stage) and e.statement is not None]
    _require(len(settled) + 1 == len(stages))
    if not settled:
        return
    through = settled[-1].plan.close
    _require(0 <= (through - binding.first).days < 366)
    calendar = closing_calendar(binding.first)
    sessions = tuple(t.date() for t in calendar.sessions_in_range(binding.first, through))
    previous = adjacent_sessions(calendar, binding.first)[0]
    history, projections, days, used = {}, [], [], set()
    balance = guard.ZERO
    count = prior_count = 0
    older, prior = None, None
    for day, event in zip(sessions, settled, strict=True):
        stage = stages[day]
        plan = stage[0]
        carry = _closing(event, stage, seen, used)
        # The two-page sweep must have ended on a short page. It includes
        # the preceding day and any earlier postings still inside the cursor.
        current = len(carry.first) + len(carry.fills) + len(event.statement.debits)
        overlap = 0
        if older:
            since = calendar.session_open(plan.close).to_pydatetime() - timedelta(seconds=1)
            overlap = sum(row.created > since for row in (*older.debits, *postings(older)))
        _require(carry.activities == current + prior_count + overlap)
        older, prior, prior_count = prior, event.statement, current
        terms = tuple(aegis_payments.Dividend.model_validate_json(row) for row in carry.terms)
        projection = pc.Terms(day, plan.lineage, terms)
        projections.append(projection)
        _require(terms_of(projection) == carry.terms
                 and pc._projection(carry.anchor, tuple(projections)) == carry.projection)
        rows = [json.loads(raw) for raw in carry.first]
        count += len(rows)
        _require(count <= 500 and carry.second == carry.first == strings(income.Page(day, rows)))
        history[day] = v3_broker.capture(day, rows)
        days.append(session(plan, terms, balance, carry.credit))
        balance += carry.credit
    with localcontext() as ctx:
        ctx.prec, ctx.rounding = 64, ROUND_HALF_EVEN
        proof = income._reconcile(binding.account, previous, through, sessions, days, history, ())
    _require(all(link.code == "DIV" and link.amount == link.claim.gross for _, link in proof.receipts))
