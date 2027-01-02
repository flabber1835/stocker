"""Replay a synthetic posted close. No mutation or permission to spend the result."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from hashlib import sha256

from stocker_batch.aegis_payments import Dividend
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json

from . import daily_fees, daily_pair, daily_statement, dispatch, execution as ex, guard
from . import guard_journal as journal, income, inventory, recheck, reentry, reentry_reads, vault
from .guard_journal import _require


@dataclass(frozen=True, repr=False)
class Terms:
    opening: date
    lineage: str
    rows: tuple[Dividend, ...]


@dataclass(frozen=True, repr=False)
class Inputs:
    """One separate fenced database and the original, independent synthetic reads."""
    cold: object
    terms: tuple[Terms, ...]
    expected: str
    first: income.Observation
    second: income.Observation
    pair: reentry_reads.Pair


@dataclass(frozen=True, repr=False)
class Receipt:
    anchor: str
    projection: str
    statement_hash: str
    credited: Decimal
    payments: int
    outstanding: int
    postings: tuple[tuple[str, str], ...]


def digest(anchor: vault.Anchor, terms: tuple[Terms, ...]) -> str:
    """Commit a separately supplied synthetic market projection before comparing any payments."""
    return _projection(vault.Anchor.model_validate(anchor).digest, terms)


def _projection(anchor_digest, terms):
    _require(type(terms) is tuple and 0 < len(terms) <= 366)
    projection, count = [], 0
    for day in terms:
        _require(type(day) is Terms and type(day.opening) is date and type(day.lineage) is str
                 and len(day.lineage) == 64 and type(day.rows) is tuple and len(day.rows) <= 100)
        count += len(day.rows)
        _require(count <= 500 and all(type(term) is Dividend for term in day.rows))
        rows = [term.model_dump(mode="json", warnings="error") for term in day.rows]
        projection.append((day.opening.isoformat(), day.lineage, rows))
    return sha256(canonical_json(["roth-posted-close/1", anchor_digest, projection])).hexdigest()


def _history(image, terms, credit):
    from . import income_carry

    # Both stages of a rotation use the same pre-sale inventory.
    plans, used, previous = {}, set(), {}
    for event in image.history.history:
        if isinstance(event, journal.Stage):
            plan = event.plan
            _require(plans.setdefault(plan.opening, plan) == plan)
            if event.statement:
                carry = event.statement.income
                if carry is not None:
                    previous[event.statement.effective] = carry
                    for item in carry.fills:
                        _require(item.key not in used)
                        used.add(item.key)
                for debit in event.statement.debits:
                    _require(debit.key not in used)
                    used.add(debit.key)
    days, balance = [], guard.ZERO
    for plan, day in zip(plans.values(), terms, strict=True):
        _require((day.opening, day.lineage) == (plan.opening, plan.lineage))
        delta = guard.ZERO
        if day.opening == terms[-1].opening:
            delta = credit
        elif image.binding.income_policy:
            saved = previous.pop(day.opening)
            _require(income_carry.terms_of(day) == saved.terms)
            delta = saved.credit
        days.append(income_carry.session(plan, day.rows, balance, delta))
        balance += delta
    _require(not previous)
    return tuple(days), used


def _income(binding, plan, days, first, second, pair, snapshot, last, used):
    _require(type(first) is type(second) is income.Observation and second.observed <= snapshot.observed)
    proof = income.compare(account=binding.account, inception=binding.first, through=plan.opening, days=days,
                           first=first, second=second, now=snapshot.observed)
    # Neither of the independent income pages may alias a paired activity page.
    containers = set()
    for batch in pair.first, pair.second:
        for reply in batch.replies:
            if reply.kind == "activities":
                containers.add(id(reply.body.rows))
                containers.update(map(id, reply.body.rows))
    for observation in first, second:
        for page in observation.pages:
            _require(id(page.rows) not in containers and all(id(row) not in containers for row in page.rows))

    references = {}
    for day, link in proof.receipts:
        _require(link.code == "DIV" and link.identifier not in used and link.amount == link.claim.gross)
        if day == plan.opening:
            _require(link.identifier not in references)
            references[link.identifier] = link.reference
        else:
            _require(binding.income_policy is not None)
    other = []
    for item in snapshot.activities:
        if item.kind != "DIV" or item.key not in references:
            other.append(item)
            continue
        _require(type(item) is inventory.Posting and item.digest == references.pop(item.key)
                 and item.created is not None and (last, 0) < (item.created, item.created_offset_ns)
                 and item.created <= first.observed)
    _require(not references)
    return proof, snapshot.model_copy(update={"activities": tuple(other)})


def _compare(ledger, binding, plan, source, anchor, image, terms, expected, statement, first, second, pair):
    _require(type(expected) is str and digest(anchor, terms) == expected)
    event, filled, remaining, last = dispatch._current(ledger, binding, plan)
    _require(not remaining and event.evidence.commitments == plan.commitments == 0)
    # A confirmed sale finishes the current group. A rotation still owes its buy group.
    _require(not dispatch._rotation(plan) or any(command.side == "buy" for command in filled))
    cash, holdings, latest, complete = journal._inventory(plan, filled, event.issued)
    _require(complete)
    close = closing_calendar(plan.close).session_close(plan.opening).to_pydatetime()
    start, end = pair.window.start, pair.clock.received
    _require(close <= start and max(latest, last) <= start)
    snapshot, since = daily_pair._snapshot(binding, plan, pair, number=source.number, bill=source.bill,
                                            earliest=start, now=end, late=True)
    reentry_reads.finish(pair, plan, snapshot.observed, end, end)
    credit = guard.fixed(snapshot.cash - cash, 2)
    _require(credit >= 0)
    days, used = _history(image, terms, credit)
    if binding.income_policy:
        orders = {result[1] for result in filled.values()}
        for item in snapshot.activities:
            if type(item) is inventory.Fill and item.order in orders:
                _require(item.key not in used)
                used.add(item.key)

    statement = daily_statement.Statement.model_validate(statement)
    charges = (ex._delivery(ledger, next(reversed(filled))).seen.daily if filled
               else daily_fees.assess(guard.ZERO, guard.ZERO))
    daily_statement.verify(statement, plan, charges, earliest=max(last, latest), observed=snapshot.observed,
                           used=used, paired=True)
    proof, remainder = _income(binding, plan, days, first, second, pair, snapshot, max(last, latest), used)
    _require(not binding.income_policy or len(used) + len(proof.receipts) <= inventory._MAX_IDS)
    if binding.income_policy:
        from . import income_carry
        for event in image.history.history:
            if isinstance(event, journal.Stage) and event.statement:
                offset = (event.statement.effective - binding.first).days
                saved = event.statement.income
                _require(income_carry.strings(first.pages[offset]) == saved.first
                         and income_carry.strings(second.pages[offset]) == saved.second)
    credited = sum((row.amount for day, row in proof.receipts if day == plan.opening), guard.ZERO)
    daily_pair._compare_balances(plan, snapshot, cash + credited, holdings, guard.ZERO)
    commands, debits = daily_pair._overlap(ledger, binding, plan, filled, since)
    for debit in statement.debits:
        _require(debit.key not in debits)
        debits[debit.key] = plan.opening, debit
    history = daily_pair._history(pair, len(commands))
    orders = daily_pair._orders(ledger, commands, history, snapshot)
    daily_pair._components(ledger, remainder, orders, debits)
    stamp = sha256(canonical_json(statement.model_dump(mode="json"))).hexdigest()
    postings = tuple((link.identifier, link.reference) for day, link in proof.receipts if day == plan.opening)
    return Receipt(anchor.digest, expected, stamp, credited, len(postings), len(proof.rights), postings), snapshot


def compare(db, cold, binding: ex.Binding, source: reentry.Source, *, terms: tuple[Terms, ...],
            expected: str, statement: daily_statement.Statement, first: income.Observation,
            second: income.Observation, pair: reentry_reads.Pair) -> Receipt | None:
    """Compare a completed simulation and its fenced restore with recorded post-close evidence."""
    try:
        _require(type(source) is reentry.Source and binding.paired_daily == "net-accrual-v1")
        with (ex._locked(db, binding, fixture=True, readonly=True, probe=True) as primary,
              ex._locked(cold, binding, fixture=True, readonly=True, probe=True) as restored):
            images = tuple((ledger, recheck.snapshot(ledger)) for ledger in (primary, restored))
            plan = ex._previous(primary, binding)
            _require(plan is not None and ex._previous(restored, binding) == plan)
            anchor, data = reentry._pinned(primary, binding, plan, source, False)
            _require(reentry._pinned(restored, binding, plan, source, True) == (anchor, data))
            image, _ = vault._open(binding, anchor, data)
            _require(image.halt is None and not image.incidents)
            receipt, _ = _compare(primary, binding, plan, source, anchor, image, terms, expected,
                                  statement, first, second, pair)
            reentry._unchanged(source, anchor, data, images)
            return receipt
    except Exception:
        return None
