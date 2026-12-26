"""Read local evidence for every due opening in the currently pinned range."""

from dataclasses import dataclass
from datetime import date

import psycopg

from deploy import rc1_paper_state
from deploy.shadow_host import require
from stocker_batch import disputes, execution, paper_coordination, paper_orders, postgres, rc1_approval, rc1_targets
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


def _read(db, owner, days):
    rows = db.execute(f"""
        SELECT a.target_session, a.rc1_verified_at, a.approval_id, a.plan_request_id, a.nonce,
               c.request_id, c.frozen_input, c.result
        FROM {paper_coordination.APPROVALS} a
        JOIN {postgres.TABLE} c ON c.target_session=a.target_session
        WHERE a.account_id=%s AND a.target_session=ANY(%s::date[])
          AND isfinite(a.rc1_verified_at) AND a.rc1_review IS NULL AND a.rc1_cash_digest IS NULL
          AND EXISTS (SELECT FROM {execution.PAPER_ACCOUNT} WHERE account_id=a.account_id)
          AND NOT EXISTS (SELECT FROM {disputes.DISPUTES} d WHERE d.target_session<=a.target_session
                          AND d.decision IS DISTINCT FROM 'confirm-original')
    """, (owner, days))
    return {day: (verified, paper_coordination.Approval(key, plan, owner, day, nonce), row)
            for day, verified, key, plan, nonce, *row in rows}


def missing(db, mandate, days, now) -> date | RestartRequired | None:
    require(not db.execute(f"SELECT {execution.SIMULATOR_SQL}").fetchone()[0])
    calendar = closing_calendar(days[-1])
    for i, day in enumerate(days):
        if i % 32 == 0:
            rows = _read(db, mandate.paper, list(days[i:i+32]))
            batch = rc1_paper_state.evidence(db, [r[0] for _, _, r in rows.values()],
                                            [a.approval_id for _, a, _ in rows.values()])
        if day not in rows:
            return day
        verified, approval, row = rows[day]
        if not calendar.session_open(day).to_pydatetime() <= verified <= now:
            return day
        selected = rc1_approval.recheck(approval, mandate.paper, day, row)
        account = rc1_targets.Account.model_validate(selected.saved["proposal"]["account"])
        require(account.session == day and account.assets["BIL"] == mandate.bill)
        rc1_paper_state._opening(db, account, selected, approval.approval_id, verified, None, batch=batch)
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
