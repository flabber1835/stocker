"""Plan-bound fixture inputs for historical simulator openings."""

from datetime import date
from decimal import Decimal, localcontext

from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from .planning import PlanningRefused, V5_SLOTS
from .v3_actions import Action
from .wealth_v3 import Book

_ACTIONS = TypeAdapter(tuple[Action, ...])


def stage(connection, key: str, session: date, events: tuple[Action, ...]):
    actions = _ACTIONS.validate_python(events)
    connection.execute("""
        INSERT INTO stocker_sim.opening_actions (plan_request_id, session, events)
        VALUES (%s, %s, %s)
    """, (key, session, Jsonb(_ACTIONS.dump_python(actions, mode="json"))))


def terminals(book: Book, events: tuple[Action, ...], deferred=()) -> list[str]:
    pending = {e.security_id for e in book.entries}
    pending.update(item["security_id"] for item in deferred)
    held = {h.security_id for h in book.holdings}
    ids = [e.security_id for e in events
           if (e.security_id in pending and e.kind in ("notice", "cash", "conversion"))
           or (e.security_id in held and e.kind == "cash")]
    if len(set(ids)) != len(ids):
        raise PlanningRefused("V3_ACTION_CONFLICT", "Conflicting terminal events")
    return sorted(ids)


def opening(connection, key, session, book, deferred):
    row = connection.execute("""
        SELECT events FROM stocker_sim.opening_actions WHERE plan_request_id = %s AND session = %s
    """, (key, session)).fetchone()
    if not row:
        raise PlanningRefused("V3_ACTIONS_MISSING", "Require the actions effective at this opening")
    return terminals(book, _ACTIONS.validate_python(row[0]), deferred)


def executable(book: Book, canceled: list[str]) -> Book:
    return book.model_copy(update={
        "entries": tuple(e for e in book.entries if e.security_id not in canceled),
        "holdings": tuple(h for h in book.holdings if h.security_id not in canceled),
    })


def waiting(book: Book, pending: list[dict], balances: dict) -> tuple[Book, list]:
    """An unfunded shadow slot has no account lot to sell."""
    held = {h.slot: h for h in book.holdings}
    retry = []
    for item in pending:
        sid = item["security_id"]
        lot = held.get(item["slot"])
        if not lot or lot.security_id != sid or sid in balances:
            raise PlanningRefused("V3_DEFERRED_MISMATCH", "Confirm the exact unfunded slot")
        if not lot.exit_reason:
            retry.append({"security_id": sid, "notional": item["notional"]})
        del held[lot.slot]
    return book.model_copy(update={"holdings": tuple(held.values())}), retry


def slot_limit(connection, key: str, session: date) -> Decimal:
    # Historical fixture journals can predate the RC1 publication tables.
    if connection.execute("SELECT to_regclass('stocker_rebuild.rc1_publication')").fetchone()[0]:
        from . import rc1_integrity

        equity = rc1_integrity.verify_current(connection, publication=(key, session))
        if equity is not None:
            return slot_budget(equity)
    row = connection.execute("""
        SELECT equity FROM stocker_sim.closing_equity WHERE plan_request_id = %s AND session = %s
    """, (key, session)).fetchone()
    if not row:
        raise PlanningRefused("V3_MARK_MISSING", "Require this plan's prior closing account equity")
    return slot_budget(row[0])


def slot_budget(equity: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 64
        return equity / V5_SLOTS
