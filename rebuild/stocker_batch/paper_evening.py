"""Run one scheduled PAPER close for the completed New York session."""

import psycopg

from .alpaca_close import run_alpaca_close, utcnow
from .alpaca_data import SIP_DELAY
from .paper_orders import MARKET_ZONE
from .planning import PlanningRefused, closing_calendar


def run_paper_evening(dsn: str, coordinator_dsn: str) -> dict:
    now = utcnow()
    session = now.astimezone(MARKET_ZONE).date()
    day = {"close_session": session.isoformat()}
    try:
        calendar = closing_calendar(session)
    except PlanningRefused as error:
        return {**day, "status": "blocked", "reason": error.reason}
    if not calendar.is_session(session):
        return {**day, "status": "skipped", "reason": "NON_TRADING_DAY"}
    if now < calendar.session_close(session).to_pydatetime() + SIP_DELAY:
        return {**day, "status": "skipped", "reason": "ALPACA_CLOSE_NOT_READY"}
    with psycopg.connect(dsn) as connection:
        return run_alpaca_close(connection, session, paper_coordinator_dsn=coordinator_dsn)
