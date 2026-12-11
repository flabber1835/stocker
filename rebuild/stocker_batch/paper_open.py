"""Execute one full exit from a committed qualification plan on PAPER."""

from datetime import date

from pydantic import ValidationError

from .alpaca_paper import PaperClient
from .execution import INTENTS, PAPER_ACCOUNT, PREFLIGHT, OpeningPlan
from .paper_orders import run_paper_session, valid_paper_symbol
from .paper_sell import PaperExit, execute_exit
from .postgres import TABLE as PLANS

PAPER_PLAN_VERSION = "held-close-v2"


def open_once(connection, client: PaperClient, session: date, plan_id: str, resume_after: str | None) -> dict:
    day = {"target_session": session.isoformat(), "plan_request_id": plan_id}
    blocked = {**day, "status": "blocked"}
    row = connection.execute(f"""
        SELECT target_session, result, (SELECT account_id FROM {PAPER_ACCOUNT})
        FROM {PLANS} WHERE request_id = %s
    """, (plan_id,)).fetchone()
    if row is None:
        return {**blocked, "reason": "NO_SAVED_PLAN"}
    target, saved, account_id = row
    if (not isinstance(saved, dict) or saved.get("status") != "planned"
            or saved.get("request_id") != plan_id or saved.get("planner_version") != PAPER_PLAN_VERSION):
        return {**blocked, "reason": "INVALID_SAVED_PLAN"}
    try:
        plan = OpeningPlan.model_validate(saved.get("plan"))
    except ValidationError:
        return {**blocked, "reason": "INVALID_SAVED_PLAN"}
    if target != session or plan.target_session != session:
        return {**blocked, "reason": "PLAN_SESSION_MISMATCH"}
    if account_id is not None and account_id != client.account_id:
        return {**blocked, "reason": "PAPER_JOURNAL_ACCOUNT_MISMATCH"}
    if not plan.exits and not plan.buys:
        return {**day, "status": "no_trade"}
    if plan.buys or len(plan.exits) != 1:
        return {**blocked, "reason": "EXPECTED_SINGLE_EXIT"}
    symbol, shares = next(iter(plan.exits.items()))
    if not valid_paper_symbol(symbol):
        return {**blocked, "reason": "PAPER_SYMBOL_INVALID"}
    if account_id is None:
        used, = connection.execute(f"""
            SELECT EXISTS (SELECT 1 FROM {INTENTS}) OR EXISTS (SELECT 1 FROM {PREFLIGHT})
        """).fetchone()
        if used:
            return {**blocked, "reason": "PAPER_JOURNAL_ALREADY_IN_USE"}

    exit_plan = PaperExit(plan_id, symbol, shares, f"paper-open-v1:{client.account_id}:{session.isoformat()}",
                          position_mismatch="PAPER_POSITION_DIFFERS_FROM_PLAN", bind_account=account_id is None)
    return {**day, **execute_exit(connection, client, session, exit_plan, resume_after=resume_after)}


def run_paper_open(dsn: str, session: date, plan_id: str, *, resume_after: str | None = None) -> dict:
    return run_paper_session(dsn, open_once, session, plan_id, resume_after)
