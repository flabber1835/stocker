"""Approve and execute one full exit from a committed plan on PAPER."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import re

from pydantic import ValidationError

from . import paper_coordination as coordination
from .alpaca_paper import PaperClient, PaperReadBlocked
from .execution import INTENTS, PAPER_ACCOUNT, PREFLIGHT, OpeningPlan, has_opening_intents, record_preflight
from .paper_buy import execute_planned_buy
from .paper_orders import run_paper_session, valid_paper_symbol
from .paper_sell import PaperExit, execute_exit, exit_order_id, planned_exit_key
from .planning import decimal_text
from .postgres import TABLE as PLANS

PAPER_PLAN_VERSION = "held-close-v2"


@dataclass(frozen=True)
class QualificationPlan:
    saved: dict
    plan: OpeningPlan
    bind_account: bool


def load_plan(connection, client: PaperClient, session: date, plan_id: str) -> QualificationPlan | dict:
    blocked = {"target_session": session.isoformat(), "plan_request_id": plan_id, "status": "blocked"}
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
    if len(plan.buys) + len(plan.exits) > 1:
        return {**blocked, "reason": "EXPECTED_SINGLE_ORDER"}
    if any(not valid_paper_symbol(symbol) for symbol in plan.buys.keys() | plan.exits.keys()):
        return {**blocked, "reason": "PAPER_SYMBOL_INVALID"}
    if any(notional % Decimal("0.01") for notional in plan.buys.values()):
        return {**blocked, "reason": "PAPER_BUY_NOTIONAL_PRECISION"}
    if account_id is None:
        used, = connection.execute(f"""
            SELECT EXISTS (SELECT 1 FROM {INTENTS}) OR EXISTS (SELECT 1 FROM {PREFLIGHT})
        """).fetchone()
        if used:
            return {**blocked, "reason": "PAPER_JOURNAL_ALREADY_IN_USE"}

    return QualificationPlan(saved, plan, account_id is None)


def record_no_trade(connection, client: PaperClient, session: date, day: dict, *, bind_account: bool) -> dict:
    plan_id = day["plan_request_id"]
    blocked = {**day, "status": "blocked"}
    if has_opening_intents(connection, session, plan_id, paper=True):
        return {**blocked, "reason": "OPENING_NO_TRADE_REQUIRED"}

    result = {**day, "status": "no_trade"}
    receipt = {**result, "paper_account_id": str(client.account_id)}
    stored = connection.execute(f"""
        SELECT result FROM {PREFLIGHT} WHERE target_session = %s AND plan_request_id = %s
    """, (session, plan_id)).fetchone()
    if stored is not None:
        return result if stored[0] == receipt else {**blocked, "reason": "PAPER_OPEN_RECEIPT_MISMATCH"}

    try:
        client.account()
    except PaperReadBlocked as error:
        return {**blocked, "reason": str(error)}
    except ValidationError:
        return {**blocked, "reason": "PAPER_RESPONSE_INVALID"}

    with connection.transaction():
        if bind_account:
            connection.execute(f"INSERT INTO {PAPER_ACCOUNT} (account_id) VALUES (%s)", (client.account_id,))
        record_preflight(connection, session, plan_id, receipt)
    return result


def approve_once(connection, client: PaperClient, coordinator_dsn: str, session: date, plan_id: str) -> dict:
    selected = load_plan(connection, client, session, plan_id)
    if isinstance(selected, dict):
        return selected
    day = {"target_session": session.isoformat(), "plan_request_id": plan_id}
    try:
        with coordination.connect(coordinator_dsn) as coordinator:
            approval_id = coordination.approve(coordinator, selected.saved, client.account_id, session)
    except coordination.CoordinationUnavailable:
        return {**day, "status": "blocked", "reason": "PAPER_COORDINATOR_UNAVAILABLE"}
    if approval_id is None:
        return {**day, "status": "blocked", "reason": "PAPER_APPROVAL_CONFLICT"}
    result = {**day, "status": "approved", "plan_approval_id": approval_id, "exits": selected.saved["plan"]["exits"]}
    if selected.plan.buys:
        result["buys"] = selected.saved["plan"]["buys"]
    return result


def execute_approved(connection, client: PaperClient, coordinator, session: date, selected: QualificationPlan,
                     approval_id: str, *, resume_after: str | None = None, submission_deadline: float | None = None) -> dict:
    plan_id = selected.saved["request_id"]
    day = {"target_session": session.isoformat(), "plan_request_id": plan_id, "plan_approval_id": approval_id}
    if selected.plan.buys:
        if resume_after is not None:
            return {**day, "status": "blocked", "reason": "PAPER_SELL_PREDECESSOR_MISSING"}
        symbol, notional = next(iter(selected.plan.buys.items()))
        intent = {**day, "security_id": symbol, "notional": decimal_text(notional),
                  "client_order_id": exit_order_id(planned_exit_key(client.account_id, session))}
        return execute_planned_buy(connection, client, session, intent, coordination.SubmissionClaims(coordinator, approval_id),
                                   bind_account=selected.bind_account, submission_deadline=submission_deadline)
    if not selected.plan.exits:
        return record_no_trade(connection, client, session, day, bind_account=selected.bind_account)
    symbol, shares = next(iter(selected.plan.exits.items()))
    exit_plan = PaperExit(plan_id, symbol, shares, planned_exit_key(client.account_id, session),
                          position_mismatch="PAPER_POSITION_DIFFERS_FROM_PLAN", bind_account=selected.bind_account,
                          claims=coordination.SubmissionClaims(coordinator, approval_id),
                          submission_deadline=submission_deadline)
    return {**day, **execute_exit(connection, client, session, exit_plan, resume_after=resume_after)}


def open_once(connection, client: PaperClient, coordinator_dsn: str, session: date, approval_id: str,
              resume_after: str | None, *, submission_deadline: float | None = None) -> dict:
    day = {"target_session": session.isoformat()}
    match = re.fullmatch(r"([0-9a-f]{64})\.[0-9a-f]{64}", approval_id)
    if match is None:
        return {**day, "status": "blocked", "reason": "PAPER_APPROVAL_ID_INVALID"}
    plan_id = match[1]
    selected = load_plan(connection, client, session, plan_id)
    if isinstance(selected, dict):
        return selected
    day.update(plan_request_id=plan_id, plan_approval_id=approval_id)
    blocked = {**day, "status": "blocked"}
    try:
        with coordination.connect(coordinator_dsn) as coordinator:
            approval = coordination.find_approval(coordinator, approval_id)
            if approval is None:
                return {**blocked, "reason": "PAPER_APPROVAL_NOT_FOUND"}
            if not coordination.approval_matches(approval, selected.saved, client.account_id, session):
                return {**blocked, "reason": "PAPER_PLAN_APPROVAL_MISMATCH"}
            return execute_approved(connection, client, coordinator, session, selected, approval_id,
                                    resume_after=resume_after, submission_deadline=submission_deadline)
    except coordination.CoordinationUnavailable:
        return {**blocked, "reason": "PAPER_COORDINATOR_UNAVAILABLE"}


def run_paper_approve(dsn: str, coordinator_dsn: str, session: date, plan_id: str) -> dict:
    return run_paper_session(dsn, approve_once, coordinator_dsn, session, plan_id)


def run_paper_open(dsn: str, coordinator_dsn: str, session: date, approval_id: str,
                   *, resume_after: str | None = None) -> dict:
    return run_paper_session(dsn, open_once, coordinator_dsn, session, approval_id, resume_after)
