"""Sell before buying in the locked, offline V3 simulator."""

import json
from functools import partial
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256

from . import disputes, execution, postgres, simulator, v3_allocation, v3_history, v3_open
from .planning import PlanningRefused, admission_notional, decimal_text
from .wealth_v3 import Book


def _invalid():
    return PlanningRefused("V3_BATCH_UNCONFIRMED", "Confirm every leg of the frozen simulator batch")


def _cash(connection) -> Decimal:
    cash = connection.execute("SELECT balance FROM stocker_sim.cash WHERE account").fetchone()
    if not cash:
        raise PlanningRefused("V3_ACCOUNT_MISMATCH", "Missing simulator cash balance")
    return cash[0]


def _resize(connection, book, plan, balances):
    exposure = Decimal(plan["target_core_exposure"])
    marks = {}
    if exposure:
        securities = json.loads(plan["resize_snapshot"], parse_float=Decimal)["market"]["securities"]
        marks = {h.security_id: Decimal(securities[h.security_id]["raw_close"]) for h in book.holdings}
    names = set(balances) | marks.keys() | {e.security_id for e in book.entries} | {v3_allocation.BILL}
    quotes = dict(connection.execute(
        "SELECT security_id, price FROM stocker_sim.quotes WHERE security_id = ANY(%s)", (list(names),),
    ))
    cash = _cash(connection)
    if "formation" in plan and (balances or cash != Decimal(plan["formation"]["cash"])):
        raise _invalid()
    orders = v3_allocation.transition(book, Decimal(plan["shadow_nav"]), exposure, marks,
                                      cash=cash, balances=balances, quotes=quotes,
                                      cap_entries=plan.get("source") == "historical")
    if plan.get("source") == "historical":
        return _historical(orders, quotes)
    for order in orders:
        if "notional" in order:
            units = simulator.buy_units(Decimal(order["notional"]), Decimal(order["opening_price"]))
            if units.denominator != 1:
                raise PlanningRefused("UNREPRESENTABLE_BUY_SHARES", "Cannot simulate the entire resize")
    return orders


def _historical(orders: list[dict], quotes: dict[str, Decimal], *, cash: Decimal | None = None,
                deferred: list | None = None, slots: dict | None = None) -> list[dict]:
    """Pin the affordable fractional quantity to its exact debit at the simulated opening."""
    funded_orders = []
    for order in orders:
        price = quotes.get(order["security_id"])
        if not price:
            raise PlanningRefused("V3_PRICE_MISSING", "Missing historical opening quote")
        order["opening_price"] = decimal_text(price)
        if "shares" in order:
            funded_orders.append(order)
            order.setdefault("retain", "0")
            if cash is not None:
                with localcontext() as ctx:
                    ctx.prec = 64
                    cash += Decimal(order["shares"]) * price
            continue
        budget = order["notional"]
        if cash is not None:
            funded = admission_notional(Decimal(budget), cash)
            if not funded and deferred is not None:
                deferred.append(dict(security_id=order["security_id"], slot=slots[order["security_id"]],
                                     notional=budget))
                continue
            if not funded:
                raise PlanningRefused("INSUFFICIENT_CASH", "No available cents for a historical admission")
            order["intended"] = budget
            budget = decimal_text(funded)
            with localcontext() as ctx:
                ctx.prec = 64
                cash -= funded
        units = int(simulator.buy_units(Decimal(budget), price))
        if not units:
            raise PlanningRefused("UNREPRESENTABLE_BUY_SHARES", "Historical purchase below one share unit")
        with localcontext() as ctx:
            ctx.prec = len(str(units)) + len(price.as_tuple().digits)
            debit = Decimal(units).scaleb(-simulator.SHARE_DECIMAL_PLACES) * price
        order.update(budget=budget, notional=decimal_text(debit))
        order.setdefault("starting_shares", "0")
        funded_orders.append(order)
    return funded_orders


def _mixed_exit(connection, key, book, symbol, balance) -> dict:
    slots = {h.slot: bool(h.exit_reason) for h in book.holdings if h.security_id == symbol}
    lots = dict(connection.execute("""
        SELECT slot, shares FROM stocker_sim.opening_lots WHERE plan_request_id = %s AND security_id = %s
    """, (key, symbol)))
    if slots.keys() != lots.keys() or sum(map(Fraction, lots.values())) != balance:
        raise PlanningRefused("V3_MIXED_LOTS", "Require complete account lots for a partial exit")
    with localcontext() as ctx:
        ctx.prec = 64
        sold = sum(q for slot, q in lots.items() if slots[slot])
        kept = balance - sold
    if (kept <= 0 or Fraction(sold) + Fraction(kept) != balance
            or Fraction(sold) != sum(Fraction(q) for slot, q in lots.items() if slots[slot])):
        raise PlanningRefused("V3_MIXED_LOTS", "Cannot represent the retained position exactly")
    return dict(security_id=symbol, shares=decimal_text(sold), retain=decimal_text(kept))


def ordinary(book, balances, exposure, limit, slots, retry, mixed_exit=None):
    selling = {lot.security_id for lot in book.holdings if lot.exit_reason}
    mixed = selling.intersection(lot.security_id for lot in book.holdings if not lot.exit_reason)
    if mixed and mixed_exit is None:
        raise PlanningRefused("V3_MIXED_LOTS", "Cannot fully sell a continuing security")
    if selling - balances.keys():
        raise PlanningRefused("V3_POSITION_MISSING", "A full exit requires a confirmed position")
    orders = [
        mixed_exit(book, sid, balances[sid]) if sid in mixed
        else {"security_id": sid, "shares": decimal_text(balances[sid])}
        for sid in sorted(selling)
    ]
    orders.extend(retry)
    for entry in sorted(book.entries, key=lambda e: e.slot):
        slots[entry.security_id] = entry.slot
        if entry.security_id in balances:
            raise PlanningRefused("V3_POSITION_EXISTS", "The new security is already held")
        amount = entry.intended if limit is None else limit
        orders.append({"security_id": entry.security_id, "notional": v3_open.dollars(amount, exposure)})
    return orders


def _orders(connection, key: str, book: Book, plan: dict, terminal: list[str],
            deferred: list | None = None) -> list[dict]:
    balances = dict(connection.execute("SELECT security_id, shares FROM stocker_sim.positions WHERE shares > 0"))
    if terminal:
        if any(sid in balances for sid in terminal):
            raise PlanningRefused("V3_ACTION_UNSETTLED", "Require the terminated position to be settled")
        book = v3_history.executable(book, terminal)
    pending = [item for item in plan.get("deferred", []) if item["security_id"] not in terminal]
    slots = {item["security_id"]: item["slot"] for item in pending}
    retry = []
    if pending:
        remaining, retry = v3_history.waiting(book, pending, balances)
        if plan["resize_snapshot"] is None:
            book = remaining
    if plan["resize_snapshot"] is not None:
        return _resize(connection, book, plan, balances)
    limit = None
    mixed_exit = None
    if plan.get("source") == "historical":
        if book.entries:
            limit = v3_history.slot_limit(connection, key, book.session)
        mixed_exit = partial(_mixed_exit, connection, key)
    orders = ordinary(book, balances, Decimal(plan["target_core_exposure"]), limit, slots, retry, mixed_exit)
    if plan.get("source") == "historical":
        quotes = dict(connection.execute(
            "SELECT security_id, price FROM stocker_sim.quotes WHERE security_id = ANY(%s)",
            ([leg["security_id"] for leg in orders],),
        ))
        return _historical(orders, quotes, cash=_cash(connection), slots=slots,
                           deferred=deferred if book.initialized else None)
    return orders


def _digest(digest: str, orders: list, terminal: list, deferred: list) -> str:
    if deferred:
        return sha256(digest.encode() + postgres.canonical_json([deferred, terminal, orders])).hexdigest()
    if terminal:
        return sha256(digest.encode() + postgres.canonical_json([terminal, orders])).hexdigest()
    return sha256(digest.encode() + postgres.canonical_json(orders)).hexdigest()


def _read(connection, session, key, digest, frozen):
    rows = connection.execute(f"""
        SELECT client_order_id, kind, security_id, shares, notional, result FROM {execution.INTENTS}
        WHERE plan_request_id = %s
    """, (key,))
    return _checked(session, key, digest, frozen, rows)


def _checked(session, key, digest, frozen, rows):
    if not isinstance(frozen, dict) or frozen.get("status") != "v3_batch":
        raise _invalid()
    orders = frozen.get("orders")
    checksum = _digest(digest, orders, frozen.get("terminal", []), frozen.get("deferred", []))
    if not isinstance(orders, list) or frozen.get("digest") != checksum:
        raise _invalid()
    expected = [dict(spec, client_order_id=f"sim-{key}-{i}", plan_request_id=key,
                     target_session=session.isoformat()) for i, spec in enumerate(orders)]
    saved = {}
    for oid, kind, symbol, shares, notional, result in rows:
        size = {"shares": decimal_text(shares)} if shares else {"notional": decimal_text(notional)}
        saved[oid] = (kind, symbol, size, result)
    if set(saved) != {o["client_order_id"] for o in expected[:len(saved)]}:
        raise _invalid()
    receipts = []
    for order in expected[:len(saved)]:
        kind, symbol, size, result = saved[order["client_order_id"]]
        if (kind != "sim_batch" or symbol != order["security_id"] or not size.items() <= order.items()
                or not isinstance(result, dict) or not order.items() <= result.items()
                or result.get("status") not in ("reconciled", "unknown", "blocked")):
            raise _invalid()
        if result["status"] == "unknown" and result != dict(order, status="unknown", reason="RECONCILIATION_REQUIRED"):
            raise _invalid()
        receipts.append(result)
    return expected, receipts


def run(connection, session: date, key: str, digest: str, book: Book, plan: dict, frozen) -> dict:
    retry = frozen is not None
    if not retry:
        if disputes.held(connection, session):
            raise PlanningRefused("PLAN_DISPUTED", "Review the original projection")
        if execution.has_opening_intents(connection, session, key, paper=False):
            raise PlanningRefused(execution.ORDER_PENDING, "Resolve outstanding orders before sizing")
        terminal = []
        if "prepared" in plan:
            terminal = v3_history.terminals(book, plan["prepared"], plan.get("deferred", []))
        elif plan.get("source") == "historical":
            terminal = v3_history.opening(connection, key, session, book, plan.get("deferred", []))
        deferred = []
        orders = _orders(connection, key, book, plan, terminal, deferred)
        frozen = execution.record_preflight(connection, session, key, {
            "status": "v3_batch", "orders": orders, "terminal": terminal, "deferred": deferred,
            "digest": _digest(digest, orders, terminal, deferred),
        })
    expected, results = _read(connection, session, key, digest, frozen)
    resumed = len(results)
    if resumed < len(expected):
        remaining = [o["client_order_id"] for o in expected[resumed:]]
        if connection.execute("SELECT 1 FROM stocker_sim.order_ids WHERE client_order_id = ANY(%s)",
                              (remaining,)).fetchone():
            raise _invalid()
    for i, order in enumerate(expected):
        if i < len(results):
            if results[i]["status"] == "unknown":
                results[i] = execution.reconcile(connection, results[i])
        else:
            if i and i == resumed:
                _verify_fills(connection, expected[:i], results)
            if disputes.held(connection, session):
                raise PlanningRefused("PLAN_DISPUTED", "Review the original projection")
            if execution.outstanding_order_id(connection, order["client_order_id"]):
                raise PlanningRefused(execution.ORDER_PENDING, "Resolve outstanding orders")
            if retry and "opening_price" in order:
                row = connection.execute("""
                    SELECT q.price, COALESCE(p.shares, 0)
                    FROM stocker_sim.quotes q LEFT JOIN stocker_sim.positions p USING (security_id)
                    WHERE q.security_id = %s
                """, (order["security_id"],)).fetchone()
                initial = (Fraction(order["starting_shares"]) if "notional" in order
                           else Fraction(order["shares"]) + Fraction(order["retain"]))
                if row != (Decimal(order["opening_price"]), initial):
                    raise _invalid()
            elif "notional" in order and "starting_shares" not in order and connection.execute(
                "SELECT 1 FROM stocker_sim.positions WHERE security_id = %s AND shares > 0",
                (order["security_id"],),
            ).fetchone():
                raise _invalid()
            shares = Decimal(order["shares"]) if "shares" in order else None
            notional = Decimal(order["notional"]) if "notional" in order else None
            results.append(execution.submit_simulated(connection, order, shares=shares, notional=notional,
                                                      kind="sim_batch"))
        if results[i]["status"] != "reconciled":
            return results[i]
        if "shares" in order and not results[i].get("filled_proceeds"):
            raise _invalid()
    return {"status": "reconciled" if expected else "no_trade", "target_session": session.isoformat(),
            "plan_request_id": key, "orders": results,
            **({"deferred": frozen["deferred"]} if frozen.get("deferred") else {})}


def require_complete(connection, session, key, digest, terminal):
    frozen = connection.execute(f"""
        SELECT result FROM {execution.PREFLIGHT} WHERE target_session = %s AND plan_request_id = %s
    """, (session, key)).fetchone()
    if not frozen or disputes.held(connection, session):
        raise _invalid()
    expected, receipts = _read(connection, session, key, digest, frozen[0])
    if frozen[0].get("terminal", []) != terminal:
        raise _invalid()
    ids = tuple(order["client_order_id"] for order in expected)
    if len(receipts) != len(ids) or execution.has_opening_intents(connection, session, key, paper=False, accepted_ids=ids):
        raise _invalid()
    if expected:
        _verify_fills(connection, expected, receipts)
    return frozen[0].get("deferred", [])


def _verify_fills(connection, expected, receipts):
    ids = [order["client_order_id"] for order in expected]
    rows = connection.execute("""
        SELECT f.client_order_id, f.security_id, f.shares, f.price, f.notional, f.proceeds, p.shares
        FROM stocker_sim.fills f JOIN stocker_sim.order_ids USING (client_order_id)
        JOIN stocker_sim.positions p USING (security_id)
        WHERE f.client_order_id = ANY(%s) AND NOT EXISTS (
            SELECT 1 FROM stocker_sim.rejections r WHERE r.client_order_id = f.client_order_id)
    """, (ids,))
    fills = {oid: rest for oid, *rest in rows}
    for order, result in zip(expected, receipts, strict=True):
        fill = fills.get(order["client_order_id"])
        if result != _fill_receipt(order, fill):
            raise _invalid()


def _fill_receipt(order, fill):
    """Verify a fill at its own opening balance and return the exact expected receipt."""
    if not fill or fill[0] != order["security_id"]:
        raise _invalid()
    _, shares, price, notional, proceeds, balance = fill
    fields = dict(order, status="reconciled", filled_shares=decimal_text(shares))
    if "shares" in order:
        if (balance != Decimal(order.get("retain", "0")) or not proceeds or notional
                or shares != Decimal(order["shares"])):
            raise _invalid()
        if "opening_price" in order and Fraction(proceeds) != Fraction(shares) * Fraction(order["opening_price"]):
            raise _invalid()
        fields.update(remaining_shares=decimal_text(balance), filled_proceeds=decimal_text(proceeds))
    else:
        if (not price or notional != Decimal(order["notional"]) or Fraction(shares) * Fraction(price) != notional
                or Fraction(shares) + Fraction(order.get("starting_shares", "0")) != balance
                or ("opening_price" in order and price != Decimal(order["opening_price"]))):
            raise _invalid()
        fields.update(position_shares=decimal_text(balance), fill_price=decimal_text(price),
                      filled_notional=order["notional"])
    return fields
