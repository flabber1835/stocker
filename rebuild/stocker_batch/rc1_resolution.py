"""Read-only broker evidence for manually resolving a past supervised opening."""

from datetime import datetime, timedelta
from hashlib import sha256

from psycopg.types.json import Jsonb

from . import execution, paper_coordination as coord, paper_morning, paper_orders, postgres
from . import rc1_approval, rc1_reconcile, v3_broker, v3_statement
from .alpaca_paper import PaperReadBlocked
from .paper_sell import exit_order_id, planned_order_key
from .planning import Contract, Session, ShadowCash


class Statement(Contract):
    session: Session
    reference: str
    preview_digest: str
    cash: ShadowCash
    positions: tuple[v3_broker.Position, ...]
    unsent_id: str | None = None
    unattempted: tuple[str, ...] = ()
    cash_links: tuple[v3_statement.Link, ...] = ()


def _require(ok):
    if not ok:
        raise PaperReadBlocked("RC1_RESOLUTION_UNCONFIRMED")


def _unsent(db, selected, key, statement):
    oid = statement.unsent_id
    if oid is None:
        return None
    result = db.execute(f"""
        SELECT i.result FROM {execution.INTENTS} i WHERE i.client_order_id=%s
          AND i.plan_request_id=%s AND i.result->>'plan_approval_id'=%s
          AND ({rc1_approval.UNSENT_INTENT})
    """, (oid, selected.saved["request_id"], key)).fetchone()
    _require(oid and result)
    receipt = result[0]
    _require(not {"broker_order_id", "broker_status", "filled_at", "filled_shares", "fill_price"} & receipt.keys())
    return receipt


def _statement(fields, account):
    supplied = fields.get("cash_links", [])
    _require(isinstance(supplied, list))
    links = []
    for entry in supplied:
        claim = entry["claim"]
        _require(isinstance(claim, dict) and "account" not in claim)
        links.append(dict(entry, claim=dict(claim, account=account)))
    statement = Statement.model_validate(dict(fields, cash_links=links))
    _require(all(link.reference.strip() != statement.reference.strip() for link in statement.cash_links))
    return statement


def _cash_digest(account, day, key, entries, statement_digest, activities_digest):
    data = dict(account=str(account), day=str(day), approval=key, links=entries,
                statement=statement_digest, activities=activities_digest)
    return sha256(postgres.canonical_json(data)).hexdigest()


def _cash_proof(account, day, key, links, statement_digest, activities_digest):
    entries = [dict(link.model_dump(mode="json"), reference=sha256(link.reference.encode()).hexdigest())
               for link in links]
    return dict(links=entries, digest=_cash_digest(account, day, key, entries, statement_digest, activities_digest))


def _cash_history(db, account, day):
    """Recover only reviewed components. Never carry their cash forward again."""
    history = []
    for session, key, review, verified, digest in db.execute(f"""
        SELECT target_session, approval_id, rc1_review, rc1_verified_at, rc1_cash_digest
        FROM {coord.APPROVALS} WHERE account_id=%s AND (rc1_review IS NOT NULL OR rc1_cash_digest IS NOT NULL)
        ORDER BY target_session
    """, (account,)):
        _require(verified and session < day and review and digest)
        proof = review["cash_proof"]
        entries = proof["links"]
        _require(isinstance(entries, list) and digest == proof["digest"] == _cash_digest(
            account, session, key, entries, review["statement"], review["activities"]))
        for entry in entries:
            link = v3_statement.Link.model_validate(entry)
            _require(link.claim.account == account and link.claim.payable <= session and link.reverses is None)
            history.append(link)
    return tuple(history)


def _proof(db, selected, key, statement, observed):
    unsent = _unsent(db, selected, key, statement)
    history = ()
    if statement.cash_links:
        _require(all(link.reverses is None for link in statement.cash_links))
        history = _cash_history(db, observed.account, observed.session)
    count = rc1_reconcile.progress(db, selected, key, observed, unsent=unsent,
                                   cash_links=statement.cash_links, reviewed_cash=history)
    sequence = sorted(selected.plan.exits) + list(selected.plan.buys)
    if not sequence:
        rc1_reconcile._receipts(db, db, selected, key, observed)
    else:
        _require(count or unsent)
    remaining = sequence[count + int(unsent is not None):]
    _require(tuple(remaining) == statement.unattempted)
    excluded = {}
    for symbol in remaining:
        side = "sell" if symbol in selected.plan.exits else "buy"
        order_key = planned_order_key(observed.account, observed.session, f"{side}:{symbol}")
        excluded[exit_order_id(order_key)] = symbol
    if excluded:
        _require(not db.execute(f"""
            SELECT EXISTS (SELECT FROM {coord.CLAIMS} WHERE client_order_id=ANY(%s))
                OR EXISTS (SELECT FROM {execution.INTENTS} WHERE client_order_id=ANY(%s))
        """, (list(excluded), list(excluded))).fetchone()[0])
    return count, unsent, excluded


def resolve(db, client, day, digest, fields):
    """The caller holds ACCOUNT_LOCK. Never change, retry or expire any intent."""
    try:
        statement = _statement(fields, client.account_id)
        _require(statement.session == day and statement.preview_digest == digest and statement.reference.strip())
        now = paper_morning.utcnow()
        _require(day < now.astimezone(paper_orders.MARKET_ZONE).date())
        approval = coord.find_session_approval(db, client.account_id, day)
        _require(approval and day in rc1_approval.pending(db))
        key = approval.approval_id
        selected = rc1_approval.load(db, client.account_id, day, key)
        _require(selected.saved["preview_digest"] == digest)
        _require(client.account().id == client.account_id and not client.open_orders())
        clock = datetime.fromisoformat(client.request("/v2/clock")["timestamp"])
        _require(clock.tzinfo and abs(now - clock) <= timedelta(minutes=2)
                 and day < clock.astimezone(paper_orders.MARKET_ZONE).date())
        rows, activities = v3_broker.activity_history(client, day)
        observed = v3_broker.Snapshot(client.account_id, day, statement.cash, statement.positions, activities)
        count, unsent, excluded = _proof(db, selected, key, statement, observed)
        if unsent:
            _require(paper_orders.lookup_order(client, unsent["client_order_id"]) is None)
        for oid in excluded:
            _require(paper_orders.lookup_order(client, oid) is None)
        with db.transaction():
            db.execute("SET LOCAL synchronous_commit = on")
            _require(_proof(db, selected, key, statement, observed) == (count, unsent, excluded))
            review = dict(statement=sha256(postgres.canonical_json(fields)).hexdigest(),
                          activities=sha256(postgres.canonical_json(rows)).hexdigest(),
                          unsent=unsent, unattempted=excluded)
            review["cash_proof"] = _cash_proof(client.account_id, day, key, statement.cash_links,
                                               review["statement"], review["activities"])
            changed = db.execute(f"""
                UPDATE {coord.APPROVALS} SET rc1_review=%s, rc1_cash_digest=%s, rc1_verified_at=clock_timestamp()
                WHERE approval_id=%s AND account_id=%s AND target_session=%s
                  AND rc1_verified_at IS NULL AND rc1_review IS NULL AND rc1_cash_digest IS NULL
            """, (Jsonb(review), review["cash_proof"]["digest"], key, client.account_id, day))
            _require(changed.rowcount == 1)
        return dict(status="resolved" if unsent or excluded else "verified", filled=count)
    except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
        raise PaperReadBlocked("RC1_RESOLUTION_UNCONFIRMED") from None
