"""Offline consistency checks for a populated, co-located RC1 PAPER journal."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
from uuid import UUID

from stocker_batch import execution, paper_coordination as coord, postgres, rc1_approval, rc1_funding
from stocker_batch import rc1_posted, rc1_resolution
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.paper_buy import buy_cost_matches, realized_buy_cost
from stocker_batch.paper_orders import (
    BROKER_EVIDENCE, UNSENT_REASONS, TERMINAL_WITHOUT_FULL_FILL, fill_matches_session, fill_status_matches,
)
from stocker_batch.paper_sell import exit_order_id, planned_order_key, sale_fill_matches
from stocker_batch.planning import decimal_text
from stocker_batch.rc1_reconcile import distinct_orders
from stocker_batch.rc1_targets import Account


def _require(ok):
    if not ok:
        raise ValueError("Inconsistent RC1 PAPER history")


def _outcome(receipt, leg, day, owner):
    status = receipt["status"]
    if owner is None:
        _require(status == "blocked" and receipt["reason"] in UNSENT_REASONS
                 and not any(k in receipt for k in BROKER_EVIDENCE))
        return
    _require(owner.int and status in ("unknown", "reconciled", "partial", "blocked"))
    # Committed before dispatch. A lookup may have added partial evidence
    # without establishing a final outcome. Preserve it without settling it.
    if "broker_order_id" not in receipt:
        _require(status == "unknown" and not {"broker_status", "filled_at", "filled_shares",
                                              "fill_price", "remaining_shares"} & receipt.keys())
        return
    broker = receipt["broker_status"]
    _require(UUID(receipt["broker_order_id"]).int and isinstance(broker, str) and broker.strip())
    filled = "filled_shares" in receipt
    _require(filled == ("fill_price" in receipt) and fill_status_matches(broker, has_fill=filled))
    if broker == "filled":
        _require(fill_matches_session(receipt.get("filled_at"), str(day)))
    else:
        _require("filled_at" not in receipt)
    if filled:
        units, price = Decimal(receipt["filled_shares"]), Decimal(receipt["fill_price"])
        _require(units.is_finite() and units > 0 and price.is_finite() and price > 0)
        if "shares" in leg:
            _require(sale_fill_matches(Decimal(leg["shares"]), units, broker))
        else:
            _require(buy_cost_matches(Decimal(leg["notional"]), realized_buy_cost(units, price), broker,
                                      funded="approved_notional" in leg, fractional="group_limit" in leg))
    if status == "unknown":
        return
    if status != "reconciled":
        _require(broker in TERMINAL_WITHOUT_FULL_FILL and receipt["reason"] == f"PAPER_ORDER_{broker.upper()}"
                 and filled == (status == "partial"))
        if "shares" in leg:
            sold = units if filled else Decimal(0)
            _require(sold < Decimal(leg["shares"])
                     and Decimal(receipt["remaining_shares"]) == Decimal(leg["starting_shares"]) - sold)
        return
    _require(broker == "filled")
    if "shares" in leg:
        _require(units == Decimal(leg["shares"]) and receipt["remaining_shares"] == leg["retain"])


def evidence(db, requests, approvals):
    """Group complete histories by their original request and approval IDs."""
    checks, intents, claims = defaultdict(list), defaultdict(dict), defaultdict(dict)
    for key, day, result in db.execute(f"""
        SELECT plan_request_id, target_session, result FROM {execution.PREFLIGHT}
        WHERE plan_request_id=ANY(%s::text[])
    """, (requests,)):
        checks[key].append((day, result))
    for key, oid, *row in db.execute(f"""
        SELECT plan_request_id, client_order_id, security_id, kind, shares, notional, result
        FROM {execution.INTENTS} WHERE plan_request_id=ANY(%s::text[])
    """, (requests,)):
        intents[key][oid] = row
    for approval, oid, owner in db.execute(f"""
        SELECT approval_id, client_order_id, owner FROM {coord.CLAIMS} WHERE approval_id=ANY(%s::text[])
    """, (approvals,)):
        claims[approval][oid] = owner
    return checks, intents, claims


def _opening(db, account, selected, approval, verified, review, *, batch=None):
    day = account.session
    key = selected.saved["request_id"]
    legs = {row["symbol"]: row for row in selected.saved["proposal"]["legs"]}
    preflights, orders, owners = batch or evidence(db, [key], [approval])
    checks, intents, claims = preflights[key], orders[key].copy(), owners[approval].copy()
    unused = bool(review and review.get("unused_handover") is True)
    posted = rc1_posted.active(selected)
    if not posted and (checks or verified and not legs and not unused):
        _require(not legs and checks == [(day, dict(status="no_trade", target_session=str(day), plan_request_id=key,
                                                   plan_approval_id=approval, paper_account_id=str(account.account)))])
    _require(distinct_orders(row[-1] for row in intents.values()))
    legs = rc1_funding.applied(db, selected, approval, legs, {row[0]: row[-1] for row in intents.values()},
                               opening=bool(posted and verified and review is None))
    # Validate the complete signed roster, including purchases skipped by funding.
    for symbol, leg in legs.items():
        _require(str(account.assets[symbol]) == leg["asset_id"]
                 and decimal_text(account.balances.get(symbol, Decimal(0))) == leg["starting_shares"])
    sequence = rc1_posted.sequence(selected, legs)
    excluded = {}
    last = None
    count = len(intents)
    for index, symbol in enumerate(sequence):
        leg = legs[symbol]
        sell = symbol in selected.plan.exits
        side = "sell" if sell else "buy"
        order_key = planned_order_key(account.account, day, f"{side}:{symbol}" if len(legs) > 1 else None)
        oid = exit_order_id(order_key)
        if index >= count:
            excluded[oid] = symbol
            continue
        name, kind, shares, notional, result = intents.pop(oid)
        _require(name == result["security_id"] == symbol and result["client_order_id"] == oid
                 and result["target_session"] == str(day) and result["plan_request_id"] == key
                 and result["plan_approval_id"] == approval and result["asset_id"] == leg["asset_id"]
                 and "previous_client_order_id" not in result)
        if sell:
            _require(kind == "paper_exit" and notional is None and "notional" not in result
                     and decimal_text(shares) == result["shares"] == leg["shares"]
                     and result.get("retained_shares", "0") == leg["retain"]
                     and Decimal(leg["starting_shares"]) - shares == Decimal(leg["retain"]) >= 0)
        else:
            cash = Decimal(result["cash_before"])
            _require(kind == "paper_entry" and shares is None and "shares" not in result
                     and decimal_text(notional) == result["notional"] == leg["notional"]
                     and cash.is_finite() and cash >= notional and decimal_text(cash) == result["cash_before"]
                     and result["starting_shares"] == leg["starting_shares"])
        owner = claims.pop(oid, None)
        _outcome(result, leg, day, owner)
        if result["status"] != "reconciled":
            _require(index == count - 1 and (not verified or owner is None
                                            or review and review.get("terminal") == result))
            last = result
    _require(not intents and not claims)
    if review is not None:
        _require(verified and (not legs or count or unused or posted and checks) and review["unattempted"] == excluded)
        if unused:
            _require(account.migration and not count and not checks and review["unsent"] is None
                     and "terminal" not in review)
            rc1_resolution.closing(db, selected, approval)
        if "terminal" in review:
            _require(last and last == review["terminal"] and review["unsent"] is None)
            rc1_resolution.closing(db, selected, approval)
        else:
            _require(review["unsent"] == last and (last is None or last["reason"] in UNSENT_REASONS))
    elif verified:
        _require(not excluded and last is None)


def verify(db, account_id: UUID, planning):
    """Require a one-to-one match from each approval back to the shadow publication."""
    _require(account_id.int and coord.dedicated(db))
    _require(db.execute(f"SELECT account_id FROM {execution.PAPER_ACCOUNT}").fetchall() == [(account_id,)])
    _require(not db.execute(f"""
        SELECT EXISTS (SELECT FROM {postgres.REJECTED_CAPTURES})
            OR EXISTS (SELECT FROM {execution.INTENTS} WHERE previous_order_id IS NOT NULL)
            OR EXISTS (SELECT FROM {execution.PREFLIGHT} WHERE plan_request_id IS NULL)
            OR EXISTS (SELECT FROM {coord.APPROVALS} WHERE NOT isfinite(rc1_verified_at) OR NOT isfinite(target_session))
    """).fetchone()[0])
    # Unique target dates and the pinned account make each matched plan distinct.
    plans, = db.execute(f"SELECT count(*) FROM {postgres.TABLE}").fetchone()
    rows = db.execute(f"""
        SELECT approval_id, target_session, nonce, rc1_verified_at, rc1_review FROM {coord.APPROVALS}
    """)
    _require(rows.rowcount == plans > 0)
    try:
        for approval, day, nonce, verified, review in rows:
            selected = rc1_approval.load(db, account_id, day, approval)
            proposal = selected.saved["proposal"]
            account = Account.model_validate(proposal["account"])
            _require(nonce.int and account.account == account_id and account.session == day)
            if account.cash_review is not None:
                from stocker_batch import rc1_opening_cash
                rc1_opening_cash.basis(db, account)
            _require(planning.execute(f"""
                SELECT p.request_id, p.plan_digest, r.target_session FROM stocker_rebuild.rc1_publication p
                JOIN {postgres.TABLE} r USING (request_id) WHERE p.session=%s
            """, (date.fromisoformat(selected.saved["reviewed_close"]),)).fetchone()
                     == (proposal["request_id"], proposal["plan_digest"], day))
            _opening(db, account, selected, approval, verified, review)
        rc1_resolution._cash_history(db, account_id, date.max)
    except (PaperReadBlocked, AttributeError, ArithmeticError, KeyError, TypeError, ValueError):
        raise ValueError("Inconsistent RC1 PAPER history") from None
