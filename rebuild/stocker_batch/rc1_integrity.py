"""Check the offline simulator against its own transaction evidence. Never repair it."""

from decimal import Decimal, localcontext
import json

from . import execution, postgres, rc1_project, v3_batch, v3_posting
from .planning import PlanningRefused


def _invalid():
    return PlanningRefused("RC1_RESTART_CONFLICT", "Check the original simulator receipts and balances")


def _settled(evidence, day, account, positions, cash):
    # Use the posted amount, which can differ from the gross dividend claim.
    for record in evidence["postings"]:
        posting = v3_posting.Posting.model_validate(record)
        cash += posting.amount
        if (posting.account, posting.session, posting.balance) != (account, day, cash):
            raise _invalid()
    for record in evidence["movements"]:
        move = v3_posting.Movement.model_validate(record)
        if (move.account, move.session, move.before) != (account, day, positions.get(move.security_id)):
            raise _invalid()
        positions[move.security_id] = move.after
        delivery = move.delivery
        if delivery:
            previous = positions.get(delivery.security_id) or None
            if previous != delivery.before or (previous and previous + delivery.shares != delivery.after):
                raise _invalid()
            positions[delivery.security_id] = delivery.after if previous else delivery.shares
    return cash


def _orders(db, day, key, digest, frozen, pending):
    if frozen is None and pending:
        return []
    if frozen == dict(status="no_trade", plan_request_id=key, target_session=str(day)):
        return []
    expected, receipts = v3_batch._read(db, day, key, digest, frozen)
    if not pending and len(receipts) != len(expected):
        raise _invalid()
    return list(zip(expected[:len(receipts)], receipts, strict=True))


def _mark(db, key, bill, cash, positions):
    equity, snapshot = db.execute(f"""
        SELECT e.equity, c.frozen_input->>'snapshot'
        FROM stocker_sim.closing_equity e JOIN {postgres.TABLE} c ON c.request_id=e.plan_request_id
        WHERE e.plan_request_id=%s
    """, (key,)).fetchone()
    market = json.loads(snapshot)["market"]["securities"]
    held = {sid: shares for sid, shares in positions.items() if shares}
    marks = {sid: Decimal(market[sid]["raw_close"]) for sid in held if sid in market}
    if rc1_project.closing_equity(cash, held.items(), marks, bill) != equity:
        raise _invalid()


def verify(db, account, last, bill):
    """Check each fill at its own opening, before later trades or corporate actions."""
    cash, seed_equity, snapshot = db.execute(f"""
        SELECT p.seed, e.equity, c.frozen_input->>'snapshot'
        FROM stocker_rebuild.rc1_publication p JOIN {postgres.TABLE} c USING (request_id)
        JOIN stocker_sim.closing_equity e ON e.plan_request_id=p.request_id
        WHERE p.seed IS NOT NULL
    """).fetchone()
    origin = json.loads(snapshot)
    if cash != seed_equity or cash != Decimal((origin.get("formation") or origin["prior"])["cash"]):
        raise _invalid()
    head, = db.execute("SELECT request_id FROM stocker_rebuild.rc1_publication WHERE session=%s", (last,)).fetchone()
    fills = {oid: values for oid, *values in db.execute("""
        SELECT client_order_id, security_id, shares, price, notional, proceeds FROM stocker_sim.fills
    """)}
    rejected = {oid: values for oid, *values in db.execute("""
        SELECT client_order_id, security_id, shares, notional, reason FROM stocker_sim.rejections
    """)}
    registered = {oid for oid, in db.execute("SELECT client_order_id FROM stocker_sim.order_ids")}
    if registered != fills.keys() | rejected.keys() or fills.keys() & rejected.keys():
        raise _invalid()

    openings = db.execute(f"""
        SELECT r.session, r.request_id, r.plan_digest, a.evidence, f.result
        FROM stocker_rebuild.rc1_rehearsal r
        LEFT JOIN stocker_sim.opening_actions a ON (a.plan_request_id,a.session)=(r.request_id,r.session)
        LEFT JOIN {execution.PREFLIGHT} f ON (f.plan_request_id,f.target_session)=(r.request_id,r.session)
        ORDER BY r.session
    """)
    positions = {}
    observed = 0
    pending = False
    with localcontext() as ctx:
        ctx.prec = 64
        for day, key, digest, evidence, frozen in openings:
            pending = day > last
            if pending:
                # A staged successor can have postings and fills after the published mark.
                _mark(db, head, bill, cash, positions)
            if not evidence or evidence["account"] != str(account) or evidence["digest"] != digest:
                raise _invalid()
            cash = _settled(evidence, day, account, positions, cash)
            for order, receipt in _orders(db, day, key, digest, frozen, pending):
                observed += 1
                oid, status = order["client_order_id"], receipt["status"]
                fill = fills.pop(oid, None)
                if not fill:
                    refusal = rejected.pop(oid, None)
                    if not pending or status == "reconciled":
                        raise _invalid()
                    expected = [order["security_id"], Decimal(order["shares"]) if "shares" in order else None,
                                Decimal(order["notional"]) if "notional" in order else None]
                    if refusal and refusal[:3] != expected:
                        raise _invalid()
                    if status == "blocked" and (not refusal or refusal[3] != receipt.get("reason")):
                        raise _invalid()
                    continue
                sid, shares, _, notional, proceeds = fill
                cash += proceeds if proceeds else -notional
                positions[sid] = positions.get(sid, 0) + (shares if notional else -shares)
                expected = v3_batch._fill_receipt(order, (*fill, positions[sid]))
                # A crash can leave a durable fill before reconciliation. Never resolve it here.
                if receipt != expected and not (pending and status == "unknown"):
                    raise _invalid()
        if not pending:
            _mark(db, head, bill, cash, positions)
    if (fills or rejected or db.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() != (observed,)
            or db.execute("SELECT balance FROM stocker_sim.cash").fetchall() != [(cash,)]
            or dict(db.execute("SELECT security_id, shares FROM stocker_sim.positions")) != positions):
        raise _invalid()
