"""Prove a closed simulator funding delay before supervised PAPER recovery."""

from decimal import Decimal

from . import execution, rc1_integrity, rc1_residual, v3_batch, v3_history, v3_open
from .planning import decimal_text


def _require(condition):
    if not condition:
        raise rc1_residual.invalid()


def _pending(plan):
    rows = plan.get("deferred", [])
    _require(isinstance(rows, list))
    pending = {}
    for row in rows:
        _require(isinstance(row, dict) and row.keys() == {"slot", "security_id", "notional"})
        sid, amount = row["security_id"], Decimal(row["notional"])
        _require(isinstance(sid, str) and sid not in pending and type(row["slot"]) is int
                 and amount.is_finite() and amount > 0 and amount == round(amount, 2)
                 and decimal_text(amount) == row["notional"])
        pending[sid] = row
    _require(len({item["slot"] for item in rows}) == len(rows))
    return pending


def transition(db, day, key, digest, previous, current):
    """Check the simulator order terms on both sides of each waiting close."""
    try:
        before, after = _pending(previous), _pending(current)
        row = db.execute(f"""
            SELECT f.result, e.equity FROM {execution.PREFLIGHT} f
            JOIN stocker_sim.closing_equity e USING (plan_request_id)
            JOIN stocker_sim.opening_actions a ON (a.plan_request_id,a.session)=(f.plan_request_id,f.target_session)
            WHERE f.plan_request_id=%s AND f.target_session=%s AND e.session=%s
        """, (key, day, previous["close_session"])).fetchone()
        _require(row and row[0].get("deferred", []) == current.get("deferred", [])
                 and not row[0].get("terminal"))
        batch, receipts = v3_batch._read(db, day, key, digest, row[0])
        orders = {o["security_id"]: o for o in batch}
        _require(len(orders) == len(batch) == len(receipts)
                 and all(r["status"] == "reconciled" for r in receipts))
        prior = previous["shadow_book"]
        held = {lot["security_id"]: lot for lot in prior["holdings"]}
        entries = {lot["security_id"]: lot for lot in prior["entries"]}
        now = {lot["security_id"]: lot for lot in current["shadow_book"]["holdings"]}
        target = Decimal(previous["target_core_exposure"])
        resize = previous["resize_snapshot"] is not None
        for sid, item in after.items():
            _require(not resize and target > 0 and sid not in orders and now[sid]["slot"] == item["slot"])
            if sid in before:
                _require(before[sid] == item and not held[sid].get("exit_reason"))
            else:
                _require(entries[sid]["slot"] == item["slot"] and sid not in held
                         and item["notional"] == v3_open.dollars(v3_history.slot_budget(row[1]), target))
        for sid in before.keys() - after.keys():
            exiting = held[sid].get("exit_reason")
            if exiting or not target:
                _require(sid not in orders and (sid not in now if exiting else resize))
                continue
            order = orders[sid]
            _require(order["starting_shares"] == "0" and Decimal(order["notional"]) > 0 and sid in now)
            if not resize:
                _require(order["intended"] == before[sid]["notional"]
                         and Decimal(order["notional"]) <= Decimal(before[sid]["notional"]))
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
        raise rc1_residual.invalid() from None


def verify(db, owner, day, key):
    """Recheck simulated fills at their original opening balances, never today's."""
    _require(db.execute("SELECT FROM stocker_sim.opening_actions WHERE session > %s", (day,)).fetchone() is None)
    _require(rc1_integrity.verify_current(db, owner, publication=(key, day)) is not None)
