"""Read-only observations of an already bound Max opening."""

from decimal import Decimal

from . import execution, paper_coordination, paper_orders, rc1_approval, rc1_funding, rc1_posted, rc1_preview
from .alpaca_paper import PaperReadBlocked
from .paper_buy import BuyOrder
from .paper_sell import SellOrder, exit_order_id, planned_order_key, sale_fill_matches


def _require(ok):
    if not ok:
        raise PaperReadBlocked("AEGIS_PAPER_HELD")


def counts(db, mandate, day=None):
    """Count durable records only. Neither a filled receipt nor a lookup verifies the batch."""
    day = mandate.first if day is None else day
    approval = paper_coordination.find_session_approval(db, mandate.paper, day)
    if not approval:
        return {}
    key = approval.approval_id
    selected = rc1_approval.load(db, mandate.paper, day, key)
    terms = selected.saved["proposal"]
    result = dict(proposed=len(selected.plan.buys))
    if day == mandate.first:
        _require(terms.get("aegis_paper") == "formation/1" and not selected.plan.exits)
    else:
        from . import aegis_continuation
        _require(mandate.first < day <= mandate.last and terms.get("aegis_paper") == "continuation/1"
                 and terms.get("aegis_series") == aegis_continuation.series(mandate))
        result.update(sales=len(selected.plan.exits))
    proof = rc1_posted._prior(db, selected) if rc1_posted.active(selected) else None
    if proof is not None:
        receipts = dict(db.execute(f"""
            SELECT security_id, result FROM {execution.INTENTS} WHERE plan_request_id=%s AND kind='paper_exit'
        """, (selected.saved["request_id"],)))
        legs = {leg["symbol"]: leg for leg in terms["legs"]}
        cash = rc1_funding.cash_after_sales(selected, legs, receipts)
        _require((day != mandate.first or cash == mandate.cash)
                 and proof == rc1_posted._proof(selected, key, receipts, cash, Decimal(proof["buying_power"])))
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
    _require(legs)
    rows = db.execute(f"""
        SELECT client_order_id, security_id, COALESCE(notional, shares), result, kind
        FROM {execution.INTENTS} WHERE plan_request_id=%s
    """, (plan,)).fetchall()
    unknown = [row for row in rows if row[3]["status"] == "unknown"]
    _require(len(unknown) == 1)
    oid, symbol, amount, pending, kind = unknown[0]
    sell = symbol in selected.plan.exits
    side = "sell" if sell else "buy"
    identity = planned_order_key(client.account_id, day, f"{side}:{symbol}" if len(legs) > 1 else None)
    _require(symbol in legs and exit_order_id(identity) == oid == pending["client_order_id"]
             and kind == ("paper_exit" if sell else "paper_entry")
             and pending["security_id"] == symbol and pending["asset_id"] == legs[symbol]["asset_id"]
             and pending["starting_shares"] == legs[symbol]["starting_shares"]
             and pending["plan_request_id"] == plan and pending["plan_approval_id"] == key
             and pending["target_session"] == str(day) and paper_coordination.has_claims(db, (oid,), key))
    receipts = {name: saved for _, name, _, saved, _ in rows}
    _require(len(receipts) == len(rows))
    if sell:
        _require(amount == Decimal(pending["shares"]) == Decimal(legs[symbol]["shares"]) > 0
                 and pending.get("retained_shares", "0") == legs[symbol]["retain"])
    else:
        funded = rc1_posted.funded(db, selected, key, legs, receipts, lookup_symbol=symbol)
        _require(amount == Decimal(funded[symbol]["notional"]) > 0)
    _require(client.account().id == client.account_id)
    raw = paper_orders.lookup_order(client, oid)
    if raw is None:
        return dict(status="unknown", reason="PAPER_ORDER_NOT_FOUND")
    order = (SellOrder if sell else BuyOrder).model_validate(raw)
    _require(order.matches(pending, side, max_wire=raw))
    if sell:
        _require(order.qty == amount and sale_fill_matches(amount, order.filled_qty, order.status))
    else:
        _require(order.notional == amount
                 and (order.status != "partially_filled" or order.partial_below_principal()))
    from . import aegis_evidence

    if "max_completion" in pending:
        _require(not sell and aegis_evidence.valid_sequence(selected.saved["proposal"],
                                                          rc1_posted.sequence(selected, funded), receipts))
    _require(aegis_evidence.unique_ack(db, pending, order.id))
    if order.status == "filled":
        _require(aegis_evidence.times(str(day), order.filled_at, intent=pending.get("intent_at"),
                                      wire=raw, record=pending))
    return dict(status="unknown", reason="AEGIS_HELD_ORDER_OBSERVED", broker_status=order.status)
