"""Bind the offline V3 projection to the simulator's own position and receipts."""

from datetime import date
from decimal import Decimal, ROUND_DOWN, localcontext

from . import disputes, execution, sentinel_checkpoints as journal
from .planning import PlanningRefused, decimal_text
from .wealth_v3 import Book
from .v3_allocation import BILL


def previous_target(connection, plan: dict) -> Decimal:
    row = connection.execute(f"""
        SELECT prior.session, prior.checkpoint_id, prior.previous_id, prior.payload, current.previous_id
        FROM {journal.TABLE} AS current LEFT JOIN {journal.TABLE} AS prior ON prior.checkpoint_id = current.previous_id
        WHERE current.checkpoint_id = %s
    """, (plan["sentinel_checkpoint_id"],)).fetchone()
    if row and row[4] is None and plan.get("source") == "historical":
        return Decimal(1)
    if row is None or row[0] is None:
        raise PlanningRefused("V3_PREDECESSOR_MISSING", "Missing the preceding Sentinel decision")
    return journal._restore(*row[:4]).decision.target


def dollars(amount: Decimal, exposure: Decimal) -> str:
    with localcontext() as ctx:
        ctx.prec = 64
        amount = (amount * exposure).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    if amount <= 0:
        raise PlanningRefused("V3_SINGLE_BUY_REQUIRED", "The admission is below one cent")
    return decimal_text(amount)


def instructions(connection, key: str, plan: dict) -> tuple[Book, dict | None]:
    book = Book.model_validate(plan["shadow_book"])
    exposure = Decimal(plan["target_core_exposure"])
    if plan["resize_snapshot"] is not None or plan.get("deferred"):
        return book, None
    order = {"target_session": plan["target_session"], "exits": {}, "buys": {}}
    if not exposure:
        return book, order
    selling = {h.security_id for h in book.holdings if h.exit_reason}
    if len(selling) + len(book.entries) > 1 or (plan.get("source") == "historical" and (selling or book.entries)):
        return book, None
    if selling:
        symbol, = selling
        if any(h.security_id == symbol and not h.exit_reason for h in book.holdings):
            raise PlanningRefused("V3_MIXED_LOTS", "Cannot fully sell a continuing security")
        # On recovery the position may already be zero. The intent owns the original size.
        row = connection.execute(f"""
            SELECT CASE WHEN i.client_order_id IS NULL THEN p.shares ELSE i.shares END
            FROM (VALUES (%s::text)) AS wanted(symbol)
            LEFT JOIN stocker_sim.positions p ON p.security_id = wanted.symbol
            LEFT JOIN {execution.INTENTS} i ON i.plan_request_id = %s AND i.kind = 'opening'
        """, (symbol, key)).fetchone()
        if not row[0]:
            raise PlanningRefused("V3_POSITION_MISSING", "A full exit requires a confirmed position")
        order["exits"][symbol] = decimal_text(row[0])
    elif book.entries:
        entry, = book.entries
        order["buys"][entry.security_id] = dollars(entry.intended, exposure)
    return book, order


def require_defensive(connection):
    if connection.execute(
        "SELECT 1 FROM stocker_sim.positions WHERE shares > 0 AND security_id <> %s LIMIT 1", (BILL,),
    ).fetchone():
        raise PlanningRefused("V3_ACCOUNT_MISMATCH", "Residual stock exposure at a zero target")


def require_opening(connection, session: date, key: str, plan: dict, digest: str, events, *, securities=None) -> tuple[Book, list]:
    if "action_account" in plan:
        from . import v3_posting
        prepared = v3_posting.require_prepared(connection, key, plan, securities)
        if events is None and securities is None:
            events = prepared
        elif prepared != events:
            raise PlanningRefused("RC1_ACTION_MISMATCH", "Confirm the prepared closing actions")
    book, order = instructions(connection, key, plan)
    if not Decimal(plan["target_core_exposure"]):
        require_defensive(connection)
    if order is None:
        from . import v3_batch, v3_history
        terminal = []
        if plan.get("source") == "historical":
            terminal = v3_history.terminals(book, events, plan.get("deferred", []))
        return book, v3_batch.require_complete(connection, session, key, digest, terminal)
    if order["buys"]:
        symbol, dollars = next(iter(order["buys"].items()))
        execution.require_reconciled_buy(connection, session, key, symbol, Decimal(dollars))
        return book, []
    if disputes.held(connection, session):
        raise PlanningRefused("PLAN_DISPUTED", "Review the disputed opening")
    if order["exits"]:
        symbol, shares = next(iter(order["exits"].items()))
        execution.require_reconciled_exit(connection, session, key, symbol, Decimal(shares))
        row = connection.execute(f"""
            SELECT f.proceeds, i.result->>'filled_proceeds'
            FROM {execution.INTENTS} i JOIN stocker_sim.fills f USING (client_order_id)
            JOIN stocker_sim.order_ids USING (client_order_id)
            JOIN stocker_sim.positions p ON p.security_id = f.security_id
            WHERE i.client_order_id = %s AND p.shares = 0
        """, (f"sim-{key}",)).fetchone()
        if not row or not row[0] or decimal_text(row[0]) != row[1]:
            raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "Confirm the full sale and cash proceeds")
    else:
        receipt = connection.execute(f"""
            SELECT result FROM {execution.PREFLIGHT} WHERE target_session = %s AND plan_request_id = %s
        """, (session, key)).fetchone()
        expected = {"status": "no_trade", "target_session": session.isoformat(), "plan_request_id": key}
        if receipt != (expected,) or execution.has_opening_intents(connection, session, key, paper=False):
            raise PlanningRefused("V3_QUIET_UNCONFIRMED", "Confirm the exact quiet opening")
    return book, []
