"""Read-only observations of a single, already bound Max formation."""

from decimal import Decimal

from . import execution, paper_coordination, paper_orders, rc1_approval, rc1_posted, rc1_preview
from .alpaca_paper import PaperReadBlocked
from .paper_buy import BuyOrder
from .paper_sell import exit_order_id, planned_order_key


def _require(ok):
    if not ok:
        raise PaperReadBlocked("AEGIS_PAPER_HELD")


def counts(db, mandate):
    """Count durable records only. Neither a filled receipt nor a lookup verifies the batch."""
    day = mandate.first
    approval = paper_coordination.find_session_approval(db, mandate.paper, day)
    if not approval:
        return {}
    key = approval.approval_id
    selected = rc1_approval.load(db, mandate.paper, day, key)
    _require(selected.saved["proposal"].get("aegis_paper") == "formation/1" and not selected.plan.exits)
    proof = rc1_posted._prior(db, selected)
    result = dict(proposed=len(selected.plan.buys))
    if proof is not None:
        _require(proof == rc1_posted._proof(selected, key, {}, mandate.cash, Decimal(proof["buying_power"])))
        result["purchases"] = sum(row["notional"] != "0" for row in proof["purchases"])
    filled, unknown = db.execute(f"""
        SELECT count(*) FILTER (WHERE result->>'status'='reconciled' AND result->>'broker_status'='filled'),
               count(*) FILTER (WHERE result->>'status'='unknown')
        FROM {execution.INTENTS}
        WHERE plan_request_id=%s AND result->>'plan_approval_id'=%s AND result->>'target_session'=%s
    """, (selected.saved["request_id"], key, str(day))).fetchone()
    return dict(result, filled=filled, unknown_orders=unknown)


def inspect_claim(db, client, selected, key):
    """Observe one existing UNKNOWN without settling it, releasing a claim or making a submission."""
    day, plan = selected.plan.target_session, selected.saved["request_id"]
    _require(db.execute("SHOW transaction_read_only").fetchone() == ("on",))
    legs = rc1_preview.verified_legs(db, client.account_id, day, selected, key)
    _require(legs and not selected.plan.exits and rc1_posted.active(selected))
    rows = db.execute(f"""
        SELECT client_order_id, security_id, notional, result FROM {execution.INTENTS}
        WHERE plan_request_id=%s AND kind='paper_entry'
    """, (plan,)).fetchall()
    unknown = [row for row in rows if row[3]["status"] == "unknown"]
    _require(len(unknown) == 1)
    oid, symbol, amount, pending = unknown[0]
    identity = planned_order_key(client.account_id, day, f"buy:{symbol}" if len(legs) > 1 else None)
    _require(symbol in legs and exit_order_id(identity) == oid == pending["client_order_id"]
             and pending["security_id"] == symbol and pending["asset_id"] == legs[symbol]["asset_id"]
             and pending["plan_request_id"] == plan and pending["plan_approval_id"] == key
             and pending["target_session"] == str(day) and paper_coordination.has_claims(db, (oid,), key))
    receipts = {name: saved for _, name, _, saved in rows}
    _require(len(receipts) == len(rows))
    funded = rc1_posted.funded(db, selected, key, legs, receipts, lookup_symbol=symbol)
    _require(amount == Decimal(funded[symbol]["notional"]) > 0 and client.account().id == client.account_id)
    raw = paper_orders.lookup_order(client, oid)
    if raw is None:
        return dict(status="unknown", reason="PAPER_ORDER_NOT_FOUND")
    order = BuyOrder.model_validate(raw)
    _require(order.matches(pending, "buy") and order.notional == amount)
    from . import aegis_evidence

    _require(aegis_evidence.unique_ack(db, pending, order.id))
    if order.status == "filled":
        _require(aegis_evidence.times(str(day), order.filled_at, intent=pending.get("intent_at"), wire=raw))
    return dict(status="unknown", reason="AEGIS_HELD_ORDER_OBSERVED", broker_status=order.status)
