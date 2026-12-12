"""Inspect the plan and durable opening evidence for one PAPER session."""

from datetime import date

import psycopg

from .execution import INTENTS, PAPER_ACCOUNT, PAPER_INITIALIZED_SQL, PREFLIGHT
from .postgres import TABLE


def paper_session_status(dsn: str, session: date) -> dict:
    day = {"session": session.isoformat()}
    try:
        with psycopg.connect(dsn) as connection:
            connection.read_only = True
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            initialized, = connection.execute(f"SELECT {PAPER_INITIALIZED_SQL}").fetchone()
            if not initialized:
                return {**day, "status": "blocked", "reason": "PAPER_JOURNAL_NOT_INITIALIZED"}
            bound, = connection.execute(f"SELECT EXISTS (SELECT 1 FROM {PAPER_ACCOUNT})").fetchone()
            result = {**day, "status": "observed", "account_bound": bound, "plan": None, "opening": None, "orders": []}
            row = connection.execute(f"""
                SELECT closing.request_id, closing.result->'plan', opening.result->>'status', opening.result->>'reason'
                  FROM {TABLE} AS closing
                  LEFT JOIN {PREFLIGHT} AS opening ON opening.target_session = closing.target_session
                                                  AND opening.plan_request_id = closing.request_id
                 WHERE closing.target_session = %s
            """, (session,)).fetchone()
            if row is None:
                return result

            plan_id, plan, opening, reason = row
            result["plan"] = {"request_id": plan_id, "close_session": plan["close_session"],
                              "shadow_cash": plan["shadow_cash"], "shadow_nav": plan["shadow_nav"],
                              "shadow_receivables": plan.get("shadow_receivables", "0"),
                              "buys": plan.get("buys", {}), "exits": plan["exits"]}
            if opening is not None:
                result["opening"] = {"status": opening, "reason": reason}
            intents = connection.execute(f"""
                SELECT client_order_id, security_id, kind, previous_order_id, result->>'status', result->>'reason'
                  FROM {INTENTS} WHERE plan_request_id = %s AND kind IN ('paper_entry', 'paper_exit')
                 ORDER BY security_id, client_order_id
            """, (plan_id,)).fetchall()
            result["orders"] = [{"client_order_id": identifier, "symbol": symbol, "kind": kind,
                                  "previous_order_id": previous, "status": status, "reason": why}
                                 for identifier, symbol, kind, previous, status, why in intents]
            return result
    except psycopg.Error:
        return {**day, "status": "blocked", "reason": "PAPER_JOURNAL_UNAVAILABLE"}
    except (KeyError, TypeError):
        return {**day, "status": "blocked", "reason": "INVALID_SAVED_PLAN"}
