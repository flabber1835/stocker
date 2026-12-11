"""Execute one saved morning order against the simulated account."""

from datetime import date
from decimal import Decimal
from fractions import Fraction

import psycopg
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter, ValidationError

from .planning import Positive, decimal_text
from .postgres import TABLE as PLANS
from .postgres import add_notional_size
from .simulator import buy_by_notional, find_outcome, sell_full_position

INTENTS = "stocker_rebuild.open_intents"
PREFLIGHT = "stocker_rebuild.open_preflight"
ACCOUNT_LOCK = (1398033227, 1)  # One simulated account per database.
ORDER_PENDING = "OUTSTANDING_ORDER_UNKNOWN"
BUY_NOTIONAL = TypeAdapter(Positive)


def initialize(connection) -> None:
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {INTENTS} (
            client_order_id text PRIMARY KEY,
            plan_request_id text UNIQUE NOT NULL REFERENCES {PLANS} (request_id),
            security_id text NOT NULL,
            shares numeric NOT NULL CHECK (shares > 0 AND shares < 'Infinity'::numeric),
            result jsonb NOT NULL
        )
    """)
    add_notional_size(connection, INTENTS)
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {PREFLIGHT} (
            target_session date NOT NULL,
            plan_request_id text REFERENCES {PLANS} (request_id),
            result jsonb NOT NULL,
            UNIQUE NULLS NOT DISTINCT (target_session, plan_request_id)
        )
    """)


def record_preflight(connection, session: date, plan_id: str | None, result: dict) -> dict:
    connection.execute(
        f"""INSERT INTO {PREFLIGHT} (target_session, plan_request_id, result)
            VALUES (%s, %s, %s) ON CONFLICT (target_session, plan_request_id)
            DO UPDATE SET result = excluded.result""",
        (session, plan_id, Jsonb(result)),
    )
    return result


def finish(connection, result: dict) -> dict:
    row = connection.execute(
        f"""UPDATE {INTENTS} SET result = %s WHERE client_order_id = %s
            AND result->>'status' = 'unknown' RETURNING result""",
        (Jsonb(result), result["client_order_id"]),
    ).fetchone()
    if row is None:
        raise RuntimeError("Simulated order is missing its unresolved intent")
    return row[0]


def reconcile(connection, pending: dict) -> dict:
    if pending["status"] != "unknown":
        return pending

    evidence = find_outcome(connection, pending["client_order_id"])
    if evidence is None or evidence.security_id != pending["security_id"]:
        return pending

    notional = Decimal(pending["notional"]) if "notional" in pending else None
    if evidence.notional != notional:
        return pending
    if notional is None and evidence.shares != Decimal(pending["shares"]):
        return pending
    if evidence.rejection is not None:
        return finish(connection, {**pending, "status": "blocked", "reason": evidence.rejection})

    shares, position = evidence.shares, evidence.position_shares
    if notional is None:
        if position != 0:
            return pending
        settlement = {"remaining_shares": decimal_text(position)}
    else:
        price = evidence.price
        if (shares is None or price is None or position is None or position < shares
                or Fraction(shares) * Fraction(price) != Fraction(notional)):
            return pending
        settlement = {"filled_notional": decimal_text(notional), "fill_price": decimal_text(price),
                      "position_shares": decimal_text(position)}

    result = {**pending, **settlement, "status": "reconciled", "filled_shares": decimal_text(shares)}
    del result["reason"]
    return finish(connection, result)


def run_simulated_open(dsn: str, session: date) -> dict:
    with psycopg.connect(dsn, autocommit=True) as connection:
        # A session lock spans both commits and is released when the worker disconnects.
        connection.execute("SELECT pg_advisory_lock(%s, %s)", ACCOUNT_LOCK)
        plan_id, plan, previous = connection.execute(
            f"""SELECT planned.request_id, planned.result->'plan',
                       COALESCE(intent.result, preflight.result)
                FROM (VALUES (%s::date)) AS requested(target_session)
                LEFT JOIN {PLANS} AS planned USING (target_session)
                LEFT JOIN {INTENTS} AS intent ON intent.plan_request_id = planned.request_id
                LEFT JOIN {PREFLIGHT} AS preflight
                  ON preflight.target_session = requested.target_session
                 AND preflight.plan_request_id IS NOT DISTINCT FROM planned.request_id""",
            (session,),
        ).fetchone()
        if previous is not None and previous.get("reason") != ORDER_PENDING:
            return reconcile(connection, previous)
        day = {"target_session": session.isoformat()}
        if plan_id is None:
            return record_preflight(connection, session, None,
                                    {**day, "status": "blocked", "reason": "NO_SAVED_PLAN"})
        exits = plan["exits"]
        buys = plan.get("buys", {})
        if not exits and not buys:
            return record_preflight(connection, session, plan_id, {**day, "status": "no_trade"})
        if len(exits) + len(buys) != 1:
            reason = "EXPECTED_SINGLE_ORDER" if buys else "EXPECTED_SINGLE_EXIT"
            return record_preflight(connection, session, plan_id, {**day, "status": "blocked", "reason": reason})

        outstanding = connection.execute(
            f"""SELECT result FROM {INTENTS} WHERE result->>'status' = 'unknown'
                ORDER BY result->>'target_session', client_order_id""",
        )
        for (intent,) in outstanding:
            if reconcile(connection, intent)["status"] == "unknown":
                blocked = {**day, "status": "blocked", "reason": ORDER_PENDING,
                           "outstanding_client_order_id": intent["client_order_id"]}
                return previous if previous == blocked else record_preflight(connection, session, plan_id, blocked)

        security_id, quantity = next(iter((buys or exits).items()))
        if buys:
            try:
                notional = BUY_NOTIONAL.validate_python(quantity)
            except ValidationError:
                return record_preflight(connection, session, plan_id,
                                        {**day, "status": "blocked", "reason": "INVALID_BUY_NOTIONAL"})
            shares = None
            size = {"notional": decimal_text(notional)}
        else:
            shares = Decimal(quantity)
            notional = None
            size = {"shares": decimal_text(shares)}

        client_order_id = f"sim-{plan_id}"
        order = {
            **day, "plan_request_id": plan_id, "client_order_id": client_order_id,
            "security_id": security_id, **size,
        }
        pending = {**order, "status": "unknown", "reason": "RECONCILIATION_REQUIRED"}
        # Autocommit makes the intent durable before any simulator call.
        connection.execute(
            f"""INSERT INTO {INTENTS} (client_order_id, plan_request_id, security_id, shares, notional, result)
                VALUES (%s, %s, %s, %s, %s, %s)""",
            (client_order_id, plan_id, security_id, shares, notional, Jsonb(pending)),
        )
        if notional is None:
            sell_full_position(connection, client_order_id, security_id, shares)
        else:
            buy_by_notional(connection, client_order_id, security_id, notional)
        return reconcile(connection, pending)
