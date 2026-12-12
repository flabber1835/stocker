"""Run one scheduled PAPER close for the completed New York session."""

from pathlib import Path

from .alpaca_close import run_alpaca_close, utcnow
from .alpaca_data import SIP_DELAY
from .execution import PAPER_INITIALIZED_SQL
from .paper_orders import MARKET_ZONE, run_paper_session
from .paper_recovery import recover_oldest_order
from .planning import PlanningRefused, closing_calendar


def close_evening(connection, client, coordinator_dsn, session, ranking_directory, refresh_ranking):
    initialized, = connection.execute(f"SELECT {PAPER_INITIALIZED_SQL}").fetchone()
    if not initialized:
        return {"close_session": session.isoformat(), "status": "blocked", "reason": "PAPER_JOURNAL_NOT_INITIALIZED"}
    recovered = recover_oldest_order(connection, client, coordinator_dsn, session)
    if recovered is not None and recovered["status"] != "reconciled":
        return recovered
    return run_alpaca_close(connection, session, paper_coordinator_dsn=coordinator_dsn,
                            ranking_directory=ranking_directory, refresh_ranking=refresh_ranking)


def run_paper_evening(dsn: str, coordinator_dsn: str, *, ranking_directory: Path | None = None, refresh_ranking: bool = False) -> dict:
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
    return run_paper_session(dsn, close_evening, coordinator_dsn, session, ranking_directory, refresh_ranking)
