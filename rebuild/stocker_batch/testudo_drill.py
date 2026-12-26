"""Durable, single-account offline opening rehearsal. No command transport."""

from contextlib import contextmanager
from decimal import Decimal
from hashlib import sha256
import json

from psycopg.pq import TransactionStatus

from . import rc1_fees, rc1_opening_cash, testudo_execution as sizing, v3_broker
from .planning import adjacent_sessions, closing_calendar, decimal_text
from .postgres import canonical_json
from .rc1_targets import Account
from .testudo_settlement import Fill, Progress, require, settle


@contextmanager
def _locked(db):
    require(db.autocommit and db.info.transaction_status == TransactionStatus.IDLE)
    with db.transaction():
        require(db.execute("SELECT pg_try_advisory_xact_lock(7833275104919)").fetchone()[0])
        require(not db.execute("""
            SELECT 1 FROM pg_namespace WHERE nspname NOT IN ('public','information_schema','testudo_drill')
            AND nspname !~ '^pg_' UNION ALL SELECT 1 FROM pg_class WHERE relnamespace='public'::regnamespace
        """).fetchone())
        yield


def initialize(db):
    """Only a new, empty database can start an independent drill."""
    with _locked(db):
        db.execute("CREATE SCHEMA testudo_drill")
        db.execute("""CREATE TABLE testudo_drill.openings (
            session date PRIMARY KEY, digest text UNIQUE NOT NULL, proposal bytea NOT NULL,
            progress bytea NOT NULL, cash numeric NOT NULL, checksum bytea NOT NULL)""")
        db.execute("""CREATE TABLE testudo_drill.seen (
            kind text, identifier text, digest text NOT NULL REFERENCES testudo_drill.openings(digest),
            PRIMARY KEY(kind, identifier))""")


def _seal(state, cash):
    return sha256(b"testudo-drill/1" + state + decimal_text(cash).encode()).digest()


def _latest(db, digest):
    row = db.execute("""SELECT session, digest, proposal, progress, cash, checksum
                        FROM testudo_drill.openings ORDER BY session DESC LIMIT 1""").fetchone()
    if digest is None:
        require(row is None)
        return None
    require(row)
    day, key, raw, data, cash, checksum = row
    proposal, state = sizing.Proposal(raw), Progress.model_validate_json(data)
    require(digest == key == proposal.digest == state.digest and proposal.plan.target_session == day
            and checksum == _seal(data, cash))
    return proposal, state, cash


def _carry(terms, state):
    if state.remaining:
        return dict(approval_id=state.digest, exposure=terms["exposure"], ownership=terms["ownership"],
                    remaining={s: decimal_text(q) for s, q in state.remaining.items()})


def _continuation(last, account, pages):
    previous, state, cash = last
    terms = json.loads(previous.payload)
    anchor = Account.model_validate(terms["account"])
    prior = adjacent_sessions(closing_calendar(account.session), account.session)[0]
    day = anchor.session
    gap = day < prior
    require(state.complete and day <= prior and account.account == anchor.account
            and account.recover_from == (day if gap else None) and account.fractional_history == _carry(terms, state)
            and account.assets["BIL"] == anchor.assets["BIL"] and day in pages)
    if gap:
        require(not state.remaining and all(not rows for date, rows in pages.items() if day < date < account.session))
    positions = tuple(v3_broker.Position(symbol=s, asset_id=account.assets[s], side="long", qty=str(q))
                      for s, q in account.balances.items())
    observed = v3_broker.Snapshot(account.account, day, cash, positions, v3_broker.capture(day, pages[day]))
    require(settle(previous, state, observed, multiplier=Decimal(1), power=cash) == state)
    older = {fee.posted for fee in anchor.cash_review.fees if fee.posted < day} if anchor.cash_review else set()
    require({d for d in pages if d < day} == older)
    for date in older:
        rc1_fees.confirm(anchor.cash_review.fees, date, v3_broker.capture(date, pages[date]))
    review = account.cash_review
    verified = rc1_opening_cash.dated(account.model_copy(update={"cash_review": None}), cash,
                                     {d: rows for d, rows in pages.items() if d > day},
                                     links=review.links if review else ())
    require(review == verified)
    if review:
        require(all(link.claim.symbol in anchor.assets and anchor.assets[link.claim.symbol]
                    == account.assets.get(link.claim.symbol) for link in review.links))
        require(all(any((fee.order is None or fee.order == fill.order)
                        and (fee.code == "CAT" or fill.command.side == "sell") for fill in state.fills)
                    for fee in review.fees))
    return terms


def _compile(db, previous, pages, inputs):
    account = Account.model_validate_json(inputs["account"].model_dump_json())
    last = _latest(db, previous)
    if last:
        prior = _continuation(last, account, pages)
        require(inputs["prior_exposure"] == Decimal(prior["exposure"]))
    else:
        require(inputs["prior_exposure"] is None and pages == {account.session: []}
                and not account.recover_from and not account.fractional_history)
    # Only a fully verified gap reaches here. Preserve its date on the receipt.
    current = account.model_copy(update={"recover_from": None})
    proposal = sizing.prepare(**(inputs | {"account": current}))
    terms = json.loads(proposal.payload)
    if account.recover_from:
        require(prior["ownership"] == terms["ownership"])
        terms["account"] = account.model_dump(mode="json")
    evidence = canonical_json({str(d): rows for d, rows in pages.items()})
    terms["drill"] = dict(previous=previous, pages=sha256(evidence).hexdigest())
    return sizing.Proposal(canonical_json(terms))


def preview(db, *, previous, pages, **inputs):
    with _locked(db):
        return _compile(db, previous, pages, inputs)


def admit(db, *, expected_digest, previous, pages, **inputs):
    require(inputs["account"].recover_from is None)
    _admit(db, expected_digest, previous, pages, inputs)


def admit_reviewed_gap(db, *, expected_digest, previous, reviewed_anchor, pages, **inputs):
    """Manual only. Admission requires an independently reviewed latest proposal and gap date."""
    require(previous and reviewed_anchor and inputs["account"].recover_from == reviewed_anchor)
    _admit(db, expected_digest, previous, pages, inputs)


def _admit(db, expected_digest, previous, pages, inputs):
    with _locked(db):
        proposal = _compile(db, previous, pages, inputs)
        require(proposal.digest == expected_digest)
        account = inputs["account"]
        raw = Progress(digest=expected_digest).model_dump_json().encode()
        db.execute("INSERT INTO testudo_drill.openings VALUES (%s,%s,%s,%s,%s,%s)",
                   (account.session, expected_digest, proposal.payload, raw, account.cash, _seal(raw, account.cash)))
        if account.cash_review:
            for fee in account.cash_review.fees:
                if fee.posted < account.session:
                    _record(db, expected_digest, "activity", fee.identifier)
            for action in {link.claim.action for link in account.cash_review.links}:
                _record(db, expected_digest, "claim", str(action))


def _record(db, digest, kind, identifier):
    require(db.execute("""INSERT INTO testudo_drill.seen VALUES (%s,%s,%s)
                          ON CONFLICT DO NOTHING RETURNING identifier""", (kind, identifier, digest)).fetchone())


def advance(db, digest: str, observed: v3_broker.Snapshot, *, multiplier: Decimal, power: Decimal,
            fill: Fill | None = None):
    """Return (state, new claim). An existing pending claim permits lookup only."""
    with _locked(db):
        proposal, prior, _ = _latest(db, digest)
        if fill is not None and prior.fills and prior.fills[-1] == fill:
            fill = None
        result = settle(proposal, prior, observed, multiplier=multiplier, power=power, fill=fill)
        if prior == result:
            return prior, None
        for identifier in result.activities.keys() - prior.activities.keys():
            _record(db, digest, "activity", identifier)
        if fill:
            _record(db, digest, "order", str(fill.order))
        data = result.model_dump_json().encode()
        db.execute("""UPDATE testudo_drill.openings SET progress=%s, cash=%s, checksum=%s WHERE digest=%s""",
                   (data, observed.cash, _seal(data, observed.cash), digest))
        return result, result.pending
