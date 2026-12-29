"""Read-only broker evidence for manually resolving a past supervised opening."""

from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256

from psycopg.types.json import Jsonb

from . import disputes, execution, paper_coordination as coord, paper_morning, paper_orders, postgres
from . import rc1_approval, rc1_posted, rc1_reconcile, v3_broker, v3_statement
from .alpaca_paper import PaperReadBlocked
from .paper_buy import BuyOrder
from .paper_sell import SellOrder, exit_order_id, planned_order_key
from .planning import Contract, Session, ShadowCash
from .rc1_targets import Account


class Statement(Contract):
    session: Session
    reference: str
    preview_digest: str
    cash: ShadowCash
    positions: tuple[v3_broker.Position, ...]
    unsent_id: str | None = None
    terminal_id: str | None = None
    unattempted: tuple[str, ...] = ()
    cash_links: tuple[v3_statement.Link, ...] = ()


def _require(ok):
    if not ok:
        raise PaperReadBlocked("RC1_RESOLUTION_UNCONFIRMED")


def _exception(db, selected, key, oid, *, terminal=False):
    if oid is None:
        return None
    result = db.execute(f"""
        SELECT i.result FROM {execution.INTENTS} i WHERE i.client_order_id=%s
          AND i.plan_request_id=%s AND i.result->>'plan_approval_id'=%s
          AND ({rc1_approval.TERMINAL_INTENT if terminal else rc1_approval.UNSENT_INTENT})
    """, (oid, selected.saved["request_id"], key)).fetchone()
    _require(oid and result)
    receipt = result[0]
    if not terminal:
        _require(not {"broker_order_id", "broker_status", "filled_at", "filled_shares", "fill_price",
                      "remaining_shares"} & receipt.keys())
    return receipt


def _confirm_terminal(client, receipt):
    raw = paper_orders.lookup_order(client, receipt["client_order_id"])
    sell = "shares" in receipt
    order = (SellOrder if sell else BuyOrder).model_validate(raw)
    _require(receipt["broker_status"] in paper_orders.TERMINAL_WITHOUT_FULL_FILL
             and order.matches(receipt, "sell" if sell else "buy")
             and (order.qty == Decimal(receipt["shares"]) if sell
                  else order.notional == Decimal(receipt["notional"])))


def _attempts(db, key):
    """Bind the reviewed executed prefix and original claim ownership to the proof."""
    rows = db.execute(f"""
        SELECT i.result, c.owner FROM {coord.CLAIMS} c
        JOIN {execution.INTENTS} i USING (client_order_id)
        WHERE c.approval_id=%s ORDER BY i.client_order_id
    """, (key,)).fetchall()
    _require(rows and all(owner.int for _, owner in rows))
    return [(receipt, str(owner)) for receipt, owner in rows]


def _statement(fields, account):
    supplied = fields.get("cash_links", [])
    _require(isinstance(supplied, list))
    links = []
    for entry in supplied:
        claim = entry["claim"]
        _require(isinstance(claim, dict) and "account" not in claim)
        links.append(dict(entry, claim=dict(claim, account=account)))
    statement = Statement.model_validate(dict(fields, cash_links=links))
    _require(statement.terminal_id is None or statement.unsent_id is None)
    _require(all(link.reference.strip() != statement.reference.strip() for link in statement.cash_links))
    return statement


def _cash_digest(account, day, key, entries, statement_digest, activities_digest, attempts=None, unused=None):
    data = dict(account=str(account), day=str(day), approval=key, links=entries,
                statement=statement_digest, activities=activities_digest)
    if attempts is not None:
        data["terminal_attempts"] = attempts
    if unused is not None:
        data["unused_handover"] = unused
    return sha256(postgres.canonical_json(data)).hexdigest()


def _cash_proof(account, day, key, links, statement_digest, activities_digest, attempts=None, unused=None):
    entries = [dict(link.model_dump(mode="json"), reference=sha256(link.reference.encode()).hexdigest())
               for link in links]
    return dict(links=entries, digest=_cash_digest(account, day, key, entries, statement_digest, activities_digest,
                                                  attempts, unused))


def _reviewed_links(db, account, session, key, review, digest):
    proof = review["cash_proof"]
    entries = proof["links"]
    attempts = _attempts(db, key) if "terminal" in review else None
    unused = review["unattempted"] if review.get("unused_handover") is True else None
    _require(isinstance(entries, list) and digest == proof["digest"] == _cash_digest(
        account, session, key, entries, review["statement"], review["activities"], attempts, unused))
    for entry in entries:
        link = v3_statement.Link.model_validate(entry)
        _require(link.claim.account == account and link.claim.payable <= session and link.reverses is None)
        yield link


def _cash_history(db, account, day, *, earlier_only=False, fee_ids=None, max_rows=None):
    """Recover only reviewed components. Never carry their cash forward again."""
    from . import rc1_opening_cash
    history = list(rc1_opening_cash.history(db, account, day, fee_ids=fee_ids, max_rows=max_rows))
    for session, key, review, verified, digest in db.execute(f"""
        SELECT target_session, approval_id, rc1_review, rc1_verified_at, rc1_cash_digest
        FROM {coord.APPROVALS} WHERE account_id=%s AND (rc1_review IS NOT NULL OR rc1_cash_digest IS NOT NULL)
        ORDER BY target_session
    """, (account,)):
        if earlier_only and session >= day:
            continue
        _require(verified and session < day and review and digest)
        history.extend(_reviewed_links(db, account, session, key, review, digest))
    return tuple(history)


def _unused(db, key, account):
    """A first handover may have expired before any attempt was possible."""
    _require(account.migration and account.migration.mode == "handover"
             and rc1_approval._journal(db, account.account) == (account.account,)
             and not disputes.paper_held(db, db, account.session))
    _require(not db.execute(f"""
        SELECT EXISTS (SELECT FROM {coord.APPROVALS} WHERE approval_id <> %s
                       OR rc1_verified_at IS NOT NULL OR rc1_review IS NOT NULL OR rc1_cash_digest IS NOT NULL)
            OR EXISTS (SELECT FROM {coord.CLAIMS}) OR EXISTS (SELECT FROM {execution.INTENTS})
            OR EXISTS (SELECT FROM {execution.PREFLIGHT}) OR EXISTS (SELECT FROM {postgres.REJECTED_CAPTURES})
    """, (key,)).fetchone()[0])


def _proof(db, selected, key, statement, observed, *, unused=False):
    if unused:
        _unused(db, key, Account.model_validate(selected.saved["proposal"]["account"]))
    unsent = _exception(db, selected, key, statement.unsent_id)
    terminal = _exception(db, selected, key, statement.terminal_id, terminal=True)
    history = ()
    if statement.cash_links:
        _require(all(link.reverses is None for link in statement.cash_links))
        fee_ids = set()
        history = _cash_history(db, observed.account, observed.session, fee_ids=fee_ids)
        _require(fee_ids.isdisjoint(item.identifier for item in observed.activity))
    sequence = []
    count = rc1_reconcile.progress(db, selected, key, observed, unsent=unsent, terminal=terminal,
                                   cash_links=statement.cash_links, reviewed_cash=history, sequence_out=sequence)
    if unused:
        _require(not count and not unsent and not terminal)
    elif not sequence:
        rc1_reconcile._receipts(db, db, selected, key, observed)
    else:
        _require(count or unsent or terminal or rc1_posted.active(selected) and rc1_posted._prior(db, selected))
    remaining = sequence[count + int(unsent is not None or terminal is not None):]
    _require(tuple(remaining) == statement.unattempted)
    attempts = _attempts(db, key) if terminal else None
    return count, unsent, terminal, _excluded(db, selected, observed, remaining), attempts


def _excluded(db, selected, observed, remaining):
    excluded = {}
    for symbol in remaining:
        side = "sell" if symbol in selected.plan.exits else "buy"
        multiple = len(selected.plan.exits) + len(selected.plan.buys) > 1
        order_key = planned_order_key(observed.account, observed.session, f"{side}:{symbol}" if multiple else None)
        excluded[exit_order_id(order_key)] = symbol
    if excluded:
        _require(not db.execute(f"""
            SELECT EXISTS (SELECT FROM {coord.CLAIMS} WHERE client_order_id=ANY(%s))
                OR EXISTS (SELECT FROM {execution.INTENTS} WHERE client_order_id=ANY(%s))
        """, (list(excluded), list(excluded))).fetchone()[0])
    return excluded


def closing(db, selected, key):
    """Return verified closing cash and shares by ticker from local evidence only."""
    try:
        account = Account.model_validate(selected.saved["proposal"]["account"])
        row = db.execute(f"""
            SELECT rc1_review, rc1_cash_digest FROM {coord.APPROVALS}
            WHERE approval_id=%s AND account_id=%s AND target_session=%s AND isfinite(rc1_verified_at)
        """, (key, account.account, account.session)).fetchone()
        _require(row and selected.saved["status"] == "rc1_supervised")
        review, digest = row
        unsent = terminal = None
        movements = ()
        if review is not None:
            movements = tuple(_reviewed_links(db, account.account, account.session, key, review, digest))
            unsent, terminal = review["unsent"], review.get("terminal")
            if unsent is not None:
                _require(unsent == _exception(db, selected, key, unsent["client_order_id"]))
            if terminal is not None:
                _require(terminal == _exception(db, selected, key, terminal["client_order_id"], terminal=True))
        else:
            _require(digest is None)
        legs, receipts = rc1_reconcile._receipts(db, db, selected, key, account, progress=True,
                                                  unsent=unsent, terminal=terminal)
        sequence = rc1_posted.sequence(selected, legs)
        if review and review.get("unused_handover") is True:
            _require(account.migration and not receipts and not unsent and not terminal)
            _require(db.execute(f"SELECT FROM {execution.PREFLIGHT} WHERE plan_request_id=%s",
                                (selected.saved["request_id"],)).fetchone() is None)
        elif not sequence:
            rc1_reconcile._receipts(db, db, selected, key, account)
        else:
            _require(unsent or receipts or rc1_posted.active(selected) and rc1_posted._prior(db, selected))
        attempted = sequence[:len(receipts)]
        _require(set(attempted) == receipts.keys())
        remaining = sequence[len(receipts) + int(unsent is not None):]
        if review is None:
            _require(not remaining)
        else:
            _require(review["unattempted"] == _excluded(db, selected, account, remaining))
        with localcontext() as ctx:
            ctx.prec = 64
            cash, holdings = account.cash, account.balances.copy()
            for symbol in attempted:
                _require(str(account.assets[symbol]) == legs[symbol]["asset_id"])
                cash += rc1_reconcile.apply_receipt(legs[symbol], receipts[symbol], holdings)
                _require(cash >= 0)
            cash += sum(link.amount for link in movements)
            _require(cash >= 0)
            return cash, holdings
    except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
        raise PaperReadBlocked("RC1_RESOLUTION_UNCONFIRMED") from None


def resolve(db, client, day, digest, fields):
    """The caller holds ACCOUNT_LOCK. Never change, retry or expire any intent."""
    from . import rc1_opening_cash

    try:
        statement = _statement(fields, client.account_id)
        _require(statement.session == day and statement.preview_digest == digest and statement.reference.strip())
        now = paper_morning.utcnow()
        _require(day < now.astimezone(paper_orders.MARKET_ZONE).date())
        approval = coord.find_session_approval(db, client.account_id, day)
        _require(approval)
        key = approval.approval_id
        selected = rc1_approval.load(db, client.account_id, day, key)
        _require(selected.saved["preview_digest"] == digest)
        unused = day not in rc1_approval.pending(db)
        if unused:
            account = Account.model_validate(selected.saved["proposal"]["account"])
            _unused(db, key, account)
            account.migration.history(client, day)
        _require(client.account().id == client.account_id and not client.open_orders())
        clock = datetime.fromisoformat(client.request("/v2/clock")["timestamp"])
        _require(clock.tzinfo and abs(now - clock) <= timedelta(minutes=2)
                 and day < clock.astimezone(paper_orders.MARKET_ZONE).date())
        rc1_opening_cash.recheck(db, Account.model_validate(selected.saved["proposal"]["account"]), client)
        rows, activities = v3_broker.activity_history(client, day)
        observed = v3_broker.Snapshot(client.account_id, day, statement.cash, statement.positions, activities)
        proof = _proof(db, selected, key, statement, observed, unused=unused)
        count, unsent, terminal, excluded, attempts = proof
        if terminal:
            _confirm_terminal(client, terminal)
        if unsent:
            _require(paper_orders.lookup_order(client, unsent["client_order_id"]) is None)
        for oid in excluded:
            _require(paper_orders.lookup_order(client, oid) is None)
        with db.transaction():
            db.execute("SET LOCAL synchronous_commit = on")
            _require(_proof(db, selected, key, statement, observed, unused=unused) == proof)
            review = dict(statement=sha256(postgres.canonical_json(fields)).hexdigest(),
                          activities=sha256(postgres.canonical_json(rows)).hexdigest(),
                          unsent=unsent, unattempted=excluded)
            if unused:
                review["unused_handover"] = True
            if terminal:
                review["terminal"] = terminal
            review["cash_proof"] = _cash_proof(client.account_id, day, key, statement.cash_links,
                                               review["statement"], review["activities"], attempts,
                                               excluded if unused else None)
            changed = db.execute(f"""
                UPDATE {coord.APPROVALS} SET rc1_review=%s, rc1_cash_digest=%s, rc1_verified_at=clock_timestamp()
                WHERE approval_id=%s AND account_id=%s AND target_session=%s
                  AND rc1_verified_at IS NULL AND rc1_review IS NULL AND rc1_cash_digest IS NULL
            """, (Jsonb(review), review["cash_proof"]["digest"], key, client.account_id, day))
            _require(changed.rowcount == 1)
        return dict(status="resolved" if unused or unsent or excluded or terminal else "verified", filled=count)
    except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
        raise PaperReadBlocked("RC1_RESOLUTION_UNCONFIRMED") from None
