"""Read local evidence for every due opening in the currently pinned range."""

from dataclasses import dataclass
from datetime import date

import psycopg

from deploy import rc1_paper_state
from deploy.shadow_host import require
from stocker_batch import disputes, paper_coordination, paper_orders, rc1_approval, rc1_targets
from stocker_batch.execution import SIMULATOR_SQL
from stocker_batch.planning import closing_calendar


def due(mandate, now):
    require(now.utcoffset() is not None)
    today = now.astimezone(paper_orders.MARKET_ZONE).date()
    if today < mandate.first:
        return []
    calendar = closing_calendar(today)
    sessions = calendar.sessions_in_range(mandate.first, min(today, mandate.last))
    return [day.date() for day in sessions
            if now >= calendar.session_open(day).to_pydatetime() + paper_orders.OPENING_WINDOW]


@dataclass(frozen=True)
class RestartRequired:
    verified: date


def missing(db, mandate, days, now) -> date | RestartRequired | None:
    require(not db.execute(f"SELECT {SIMULATOR_SQL}").fetchone()[0])
    calendar = closing_calendar(days[-1])
    rows = {day: (key, verified) for day, key, verified in db.execute(f"""
        SELECT target_session, approval_id, rc1_verified_at FROM {paper_coordination.APPROVALS}
        WHERE account_id=%s AND target_session BETWEEN %s AND %s
          AND isfinite(rc1_verified_at) AND rc1_review IS NULL AND rc1_cash_digest IS NULL
    """, (mandate.paper, days[0], days[-1]))}
    for day in days:
        if day not in rows or disputes.held(db, day):
            return day
        key, verified = rows[day]
        if not calendar.session_open(day).to_pydatetime() <= verified <= now:
            return day
        selected = rc1_approval.load(db, mandate.paper, day, key)
        account = rc1_targets.Account.model_validate(selected.saved["proposal"]["account"])
        require(account.session == day and account.assets["BIL"] == mandate.bill)
        rc1_paper_state._opening(db, account, selected, key, verified, None)
        if day == days[-1] and account.reduce_only:
            return RestartRequired(day)
    return None


def check(state, mandate, now):
    days = due(mandate, now)
    if not days:
        return None
    # Do not read market.env or acquire the account lock during a startup check.
    socket = str(state / "socket")
    with psycopg.connect(host=socket, dbname="paper", user="rc1_paper", connect_timeout=5) as db:
        db.read_only = True
        db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        require(db.info.host == socket and 160000 <= db.info.server_version < 170000)
        require(db.execute("""
            SELECT current_database(), current_user, current_setting('listen_addresses'),
                   inet_server_addr() IS NULL, current_setting('transaction_read_only')
        """).fetchone() == ("paper", "rc1_paper", "", True, "on"))
        return missing(db, mandate, days, now)
