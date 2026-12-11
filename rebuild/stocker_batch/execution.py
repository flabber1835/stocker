"""Execute the single-exit morning slice against the simulated account."""

from datetime import date
from decimal import Decimal

import psycopg
from psycopg.types.json import Jsonb

from .planning import decimal_text
from .postgres import TABLE as PLANS
from .simulator import PositionMismatch, position_shares, sell_full_position

INTENTS = "stocker_rebuild.open_intents"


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


def finish(connection, result: dict) -> dict:
    row = connection.execute(
        f"""UPDATE {INTENTS} SET result = %s WHERE client_order_id = %s
            AND result->>'status' = 'unknown' RETURNING result""",
        (Jsonb(result), result["client_order_id"]),
    ).fetchone()
    if row is None:
        raise RuntimeError("Simulated exit is missing an unresolved intent")
    return row[0]


def run_simulated_open(dsn: str, session: date) -> dict:
    with psycopg.connect(dsn, autocommit=True) as connection:
        with connection.transaction():
            row = connection.execute(
                f"""SELECT planned.request_id, planned.result->'plan', intent.result
                    FROM {PLANS} AS planned
                    LEFT JOIN {INTENTS} AS intent ON intent.plan_request_id = planned.request_id
                    WHERE planned.target_session = %s""",
                (session,),
            ).fetchone()
            day = {"target_session": session.isoformat()}
            if row is None:
                return {**day, "status": "blocked", "reason": "NO_SAVED_PLAN"}
            plan_id, plan, previous = row
            if previous is not None:
                return previous
            exits = plan["exits"]
            if not exits:
                return {**day, "status": "no_trade"}
            if len(exits) != 1:
                return {**day, "status": "blocked", "reason": "EXPECTED_SINGLE_EXIT"}
            security_id, quantity = next(iter(exits.items()))
            shares = Decimal(quantity)
            client_order_id = f"sim-{plan_id}"
            order = {
                **day, "plan_request_id": plan_id, "client_order_id": client_order_id,
                "security_id": security_id, "shares": decimal_text(shares),
            }
            pending = {**order, "status": "unknown", "reason": "RECONCILIATION_REQUIRED"}
            claim = connection.execute(
                f"""INSERT INTO {INTENTS} (client_order_id, plan_request_id, security_id, shares, result)
                    VALUES (%s, %s, %s, %s, %s) ON CONFLICT (plan_request_id) DO NOTHING
                    RETURNING client_order_id""",
                (client_order_id, plan_id, security_id, shares, Jsonb(pending)),
            ).fetchone()
            if claim is None:
                return connection.execute(
                    f"SELECT result FROM {INTENTS} WHERE plan_request_id = %s", (plan_id,),
                ).fetchone()[0]

        # The intent transaction has committed before the simulator is called.
        try:
            filled = sell_full_position(connection, client_order_id, security_id, shares)
        except PositionMismatch:
            return finish(connection, {**order, "status": "blocked", "reason": "POSITION_MISMATCH"})
        remaining = position_shares(connection, security_id)
        if filled != shares or remaining != Decimal(0):
            return pending

        return finish(connection, {
            **order, "status": "reconciled", "filled_shares": decimal_text(filled),
            "remaining_shares": decimal_text(remaining),
        })
