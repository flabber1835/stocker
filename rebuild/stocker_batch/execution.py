"""Execute the single-exit morning slice against the simulated account."""

from datetime import date
from decimal import Decimal

import psycopg
from psycopg.types.json import Jsonb

from .planning import decimal_text
from .postgres import TABLE as PLANS
from .simulator import PositionMismatch, find_fill, sell_full_position

INTENTS = "stocker_rebuild.open_intents"
PREFLIGHT = "stocker_rebuild.open_preflight"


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
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {PREFLIGHT} (
            target_session date NOT NULL,
            plan_request_id text REFERENCES {PLANS} (request_id),
            result jsonb NOT NULL,
            UNIQUE NULLS NOT DISTINCT (target_session, plan_request_id)
        )
    """)


def record_preflight_block(
    connection, session: date, plan_id: str | None, reason: str,
) -> dict:
    result = {"target_session": session.isoformat(), "status": "blocked", "reason": reason}
    row = connection.execute(
        f"""INSERT INTO {PREFLIGHT} (target_session, plan_request_id, result)
            VALUES (%s, %s, %s) ON CONFLICT (target_session, plan_request_id) DO NOTHING
            RETURNING result""",
        (session, plan_id, Jsonb(result)),
    ).fetchone()
    if row is not None:
        return row[0]
    return connection.execute(
        f"""SELECT result FROM {PREFLIGHT}
            WHERE target_session = %s AND plan_request_id IS NOT DISTINCT FROM %s""",
        (session, plan_id),
    ).fetchone()[0]


def finish(connection, result: dict) -> dict:
    row = connection.execute(
        f"""UPDATE {INTENTS} SET result = %s WHERE client_order_id = %s
            AND result->>'status' = 'unknown' RETURNING result""",
        (Jsonb(result), result["client_order_id"]),
    ).fetchone()
    if row is None:
        # Another worker may have reconciled this intent while we read the fill.
        row = connection.execute(
            f"SELECT result FROM {INTENTS} WHERE client_order_id = %s",
            (result["client_order_id"],),
        ).fetchone()
        if row is None:
            raise RuntimeError("Simulated exit is missing its saved intent")
    return row[0]


def reconcile(connection, pending: dict) -> dict:
    if pending["status"] != "unknown":
        return pending

    evidence = find_fill(connection, pending["client_order_id"])
    if evidence is None:
        return pending

    security_id, filled, remaining = evidence
    if security_id != pending["security_id"] or filled != Decimal(pending["shares"]) or remaining != 0:
        return pending

    result = {**pending, "status": "reconciled", "filled_shares": decimal_text(filled),
              "remaining_shares": decimal_text(remaining)}
    del result["reason"]
    return finish(connection, result)


def run_simulated_open(dsn: str, session: date) -> dict:
    with psycopg.connect(dsn, autocommit=True) as connection:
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
        if previous is not None:
            return reconcile(connection, previous)
        if plan_id is None:
            return record_preflight_block(connection, session, None, "NO_SAVED_PLAN")
        exits = plan["exits"]
        day = {"target_session": session.isoformat()}
        if not exits:
            return {**day, "status": "no_trade"}
        if len(exits) != 1:
            return record_preflight_block(connection, session, plan_id, "EXPECTED_SINGLE_EXIT")
        security_id, quantity = next(iter(exits.items()))
        shares = Decimal(quantity)
        client_order_id = f"sim-{plan_id}"
        order = {
            **day, "plan_request_id": plan_id, "client_order_id": client_order_id,
            "security_id": security_id, "shares": decimal_text(shares),
        }
        pending = {**order, "status": "unknown", "reason": "RECONCILIATION_REQUIRED"}
        # Autocommit makes the intent durable before any simulator call.
        claim = connection.execute(
            f"""INSERT INTO {INTENTS} (client_order_id, plan_request_id, security_id, shares, result)
                VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING
                RETURNING client_order_id""",
            (client_order_id, plan_id, security_id, shares, Jsonb(pending)),
        ).fetchone()
        if claim is None:
            previous = connection.execute(
                f"SELECT result FROM {INTENTS} WHERE plan_request_id = %s", (plan_id,),
            ).fetchone()[0]
            return reconcile(connection, previous)

        try:
            sell_full_position(connection, client_order_id, security_id, shares)
        except PositionMismatch:
            return finish(connection, {**order, "status": "blocked", "reason": "POSITION_MISMATCH"})
        return reconcile(connection, pending)
