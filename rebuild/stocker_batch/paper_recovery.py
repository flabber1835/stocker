"""Recover one durable PAPER order and classify scheduled job outcomes."""

from datetime import date
from os import EX_TEMPFAIL

from .execution import INTENTS, ORDER_PENDING
from .paper_open import open_once

TRANSIENT_FAILURES = {
    "ALPACA_BARS_INCOMPLETE", "ALPACA_DATA_INCOMPLETE", "ALPACA_DATA_UNAVAILABLE",
    "PAPER_BROKER_UNAVAILABLE", "PAPER_COORDINATOR_UNAVAILABLE", "PAPER_RANKING_WINDOW_MISSING", ORDER_PENDING,
}


def retry_exit_code(result: dict, success: set[str]) -> int:
    if result["status"] in success:
        return 0
    if result["status"] == "unknown" or result.get("reason") in TRANSIENT_FAILURES:
        return EX_TEMPFAIL
    return 1


def recover_oldest_order(connection, client, coordinator_dsn: str, through: date) -> dict | None:
    row = connection.execute(f"""
        SELECT client_order_id, security_id, result->>'target_session', result->>'plan_approval_id'
        FROM {INTENTS} WHERE result->>'status' = 'unknown' AND kind IN ('paper_exit', 'paper_entry')
          AND result->>'target_session' <= %s
        ORDER BY result->>'target_session', client_order_id LIMIT 1
    """, (through.isoformat(),)).fetchone()
    if row is None:
        return None
    order_id, symbol, target, approval_id = row
    if approval_id is None:
        return {"target_session": target, "client_order_id": order_id, "status": "blocked",
                "reason": "PAPER_RECOVERY_APPROVAL_MISSING"}
    try:
        session = date.fromisoformat(target)
    except ValueError:
        return {"client_order_id": order_id, "status": "blocked", "reason": "PAPER_RECOVERY_INTENT_MISMATCH"}
    result = open_once(connection, client, coordinator_dsn, session, approval_id, None,
                       submission_deadline=float("-inf"), recovery_symbol=symbol)
    if result.get("client_order_id", order_id) != order_id:
        return {"target_session": target, "client_order_id": order_id, "status": "blocked",
                "reason": "PAPER_RECOVERY_INTENT_MISMATCH"}
    return {"client_order_id": order_id, **result}
