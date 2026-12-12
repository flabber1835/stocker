"""Run one scheduled PAPER opening using the committed Alpaca close."""

from datetime import date, datetime, timedelta, timezone
from time import monotonic

from . import paper_coordination as coordination
from .alpaca_paper import PaperClient
from .execution import PAPER_INITIALIZED_SQL
from .paper_open import execute_approved, load_plan
from .paper_orders import MARKET_ZONE, past_deadline, run_paper_session
from .paper_recovery import recover_oldest_order
from .planning import ALPACA_CLOSE_SOURCE, CloseInput, PlanningRefused, closing_calendar
from .postgres import TABLE, alpaca_capture_id

OPENING_WINDOW = timedelta(minutes=15)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def open_morning(connection, client: PaperClient, coordinator_dsn: str, session: date, previous: date,
                 deadline: float) -> dict:
    blocked = {"target_session": session.isoformat(), "status": "blocked"}
    initialized, = connection.execute(f"SELECT {PAPER_INITIALIZED_SQL}").fetchone()
    if not initialized:
        return {**blocked, "reason": "PAPER_JOURNAL_NOT_INITIALIZED"}
    recovered = recover_oldest_order(connection, client, coordinator_dsn, previous)
    if recovered is not None and recovered["status"] != "reconciled":
        return recovered
    row = connection.execute(f"SELECT request_id, frozen_input FROM {TABLE} WHERE target_session = %s", (session,)).fetchone()
    if row is None:
        return {**blocked, "reason": "NO_SAVED_PLAN"}
    plan_id, frozen = row
    blocked["plan_request_id"] = plan_id
    try:
        capture = CloseInput.model_validate(frozen)
    except ValueError:
        return {**blocked, "reason": "PAPER_MORNING_CAPTURE_INVALID"}
    if (capture.snapshot.source != ALPACA_CLOSE_SOURCE or capture.snapshot.session != previous
            or alpaca_capture_id(frozen) != plan_id):
        return {**blocked, "reason": "PAPER_MORNING_CAPTURE_INVALID"}
    selected = load_plan(connection, client, session, plan_id)
    if isinstance(selected, dict):
        return selected
    selected_candidates = {capture.admission_candidate} if capture.admission_candidate is not None else set()
    if selected.plan.buys.keys() != selected_candidates:
        return {**blocked, "reason": "PAPER_ADMISSION_CAPTURE_MISMATCH"}
    try:
        with coordination.connect(coordinator_dsn) as coordinator:
            approval = coordination.find_session_approval(coordinator, client.account_id, session)
            if approval is None:
                if (selected.plan.exits or selected.plan.buys) and past_deadline(deadline):
                    return {**blocked, "reason": "PAPER_MARKET_WINDOW_ELAPSED"}
                approval_id = coordination.approve(coordinator, selected.saved, client.account_id, session)
                if approval_id is None:
                    return {**blocked, "reason": "PAPER_APPROVAL_CONFLICT"}
            else:
                if not coordination.approval_matches(approval, selected.saved, client.account_id, session):
                    return {**blocked, "reason": "PAPER_PLAN_APPROVAL_MISMATCH"}
                approval_id = approval.approval_id
            return execute_approved(connection, client, coordinator, session, selected, approval_id,
                                    submission_deadline=deadline)
    except coordination.CoordinationUnavailable:
        return {**blocked, "reason": "PAPER_COORDINATOR_UNAVAILABLE"}


def run_paper_morning(dsn: str, coordinator_dsn: str) -> dict:
    started = monotonic()
    now = utcnow()
    session = now.astimezone(MARKET_ZONE).date()
    day = {"target_session": session.isoformat()}
    try:
        calendar = closing_calendar(session)
    except PlanningRefused as error:
        return {**day, "status": "blocked", "reason": error.reason}
    if not calendar.is_session(session):
        return {**day, "status": "skipped", "reason": "NON_TRADING_DAY"}
    opened = calendar.session_open(session).to_pydatetime()
    if now < opened:
        return {**day, "status": "skipped", "reason": "PAPER_MARKET_NOT_OPEN_FOR_SESSION"}
    deadline = started + (opened + OPENING_WINDOW - now).total_seconds()
    previous = calendar.previous_session(session).date()
    return run_paper_session(dsn, open_morning, coordinator_dsn, session, previous, deadline)
