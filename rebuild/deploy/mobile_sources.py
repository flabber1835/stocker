"""Read display fields from the published strategy and PAPER journal only."""

from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from pydantic import TypeAdapter

from deploy import rc1_paper_state
from stocker_batch import disputes, execution, paper_coordination as coord, paper_orders, postgres
from stocker_batch import rc1_approval, rc1_auto_open, rc1_report, rc1_targets
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import V5_SLOTS, closing_calendar, decimal_text
from stocker_batch.ranking import COOLDOWN_SESSIONS
from stocker_batch.v3_choice import Cooldown


class Stale(ValueError):
    """Display evidence from an earlier session than the one due."""


def _require(ok):
    if not ok:
        raise ValueError("Unavailable display evidence")


def _number(value: Decimal):
    _require(value.is_finite() and value > 0 and value.adjusted() < 30 and value.as_tuple().exponent >= -100)
    return decimal_text(value)


def _symbol(value):
    _require(paper_orders.valid_paper_symbol(value))
    return value


def _slots(snapshot, cooling):
    slots = [dict(number=i + 1, symbol=None, shares=None, exit=False, entry=None, cooldown=0)
             for i in range(V5_SLOTS)]

    def seat(index):
        _require(type(index) is int and 0 <= index < len(slots))
        return slots[index]

    for item in TypeAdapter(list[Cooldown]).validate_python(cooling):
        row = seat(item.slot)
        _require(not row["cooldown"])
        row["cooldown"] = COOLDOWN_SESSIONS - item.age
    for lot in snapshot["holdings"]:
        row = seat(lot["slot"])
        _require(not row["cooldown"] and row["symbol"] is None)
        row.update(symbol=_symbol(lot["symbol"]), shares=_number(Decimal(lot["shares"])),
                   exit=lot["exit_reason"] is not None)
    for admission in snapshot["entries"]:
        row = seat(admission["slot"])
        _require(not row["cooldown"] and row["entry"] is None and row["symbol"] is None)
        row["entry"] = _symbol(admission["symbol"])
    return slots


def next_open(now: datetime) -> str:
    """The next exchange opening is independent of any published plan."""
    _require(now.tzinfo is not None)
    today = now.astimezone(paper_orders.MARKET_ZONE).date()
    calendar = closing_calendar(today)
    session = calendar.date_to_session(today, direction="next")
    opening = calendar.session_open(session).to_pydatetime()
    if opening <= now:
        opening = calendar.session_open(calendar.next_session(session)).to_pydatetime()
    return opening.astimezone(timezone.utc).isoformat()


def _current(day, now: datetime, *, opening):
    _require(now.tzinfo is not None)
    local = now.astimezone(paper_orders.MARKET_ZONE)
    today = local.date()
    calendar = closing_calendar(today)
    expected = calendar.date_to_session(today, direction="previous").date()
    if expected == today:
        deadline = (calendar.session_open(today).to_pydatetime() + paper_orders.OPENING_WINDOW
                    if opening else datetime.combine(today, time(17, 10), local.tzinfo))
        if now < deadline:
            expected = calendar.previous_session(today).date()
    if day < expected:
        raise Stale()
    start = calendar.session_open if opening else calendar.session_close
    _require(calendar.is_session(day) and start(day).to_pydatetime() <= now)


def plan(db, shadow: UUID, now: datetime):
    row = db.execute(f"""
        SELECT p.session, p.account, c.digest, r.result->'plan'->'shadow_book'->'cooling'
        FROM stocker_rebuild.rc1_publication p
        LEFT JOIN {postgres.TABLE} r USING (request_id)
        LEFT JOIN stocker_rebuild.rc1_panel c ON p.session=c.session AND p.capture=c.digest
        WHERE NOT ({execution.PAPER_INITIALIZED_SQL} OR EXISTS (SELECT FROM {execution.PAPER_ACCOUNT}))
        ORDER BY p.session DESC LIMIT 1
    """).fetchone()
    _require(shadow.int and row and row[1] == shadow and row[2])
    close, _, capture, cooling = row
    _current(close, now, opening=False)
    opening = closing_calendar(close).next_session(close).date()
    _require(not disputes.held(db, opening))
    snapshot = rc1_report._decision(db, close, capture)
    target, previous = snapshot["exposure"], snapshot["previous"]
    levels = ("0", "0.55", "1")
    _require(target in levels and previous in levels and snapshot["opening"] == str(opening))
    return dict(close=str(close), opening=str(opening), target=target, previous=previous,
                slots=_slots(snapshot, cooling))


class OpeningInProgress(Exception):
    """The automated session still owns the account. No fill rows are publishable."""


class OpeningTransition(ValueError):
    """Verification may have committed during this poll. Require a fresh proof."""


def _working(db, digest):
    return db.execute("""
        SELECT EXISTS (
            SELECT FROM pg_locks l JOIN pg_stat_activity a USING(pid)
            WHERE l.database=a.datid AND a.datname=current_database() AND a.usename=current_user
              AND l.pid<>pg_backend_pid() AND l.locktype='advisory' AND l.mode='ExclusiveLock'
              AND l.granted AND l.classid=%s AND l.objid=%s AND l.objsubid=2 AND a.application_name=%s
        )
    """, (*execution.ACCOUNT_LOCK, rc1_auto_open.worker_label(digest))).fetchone()[0]


def fills(db, paper: UUID, now: datetime, *, confirm=None):
    bound, outstanding = rc1_approval.journal_state(db, paper)
    _require(paper.int and bound == (paper,))
    approvals = db.execute(f"""
        SELECT target_session, approval_id, rc1_verified_at, rc1_review,
               rc1_review IS NULL AND rc1_cash_digest IS NULL
        FROM {coord.APPROVALS}
        WHERE account_id=%s ORDER BY target_session DESC LIMIT 5
    """, (paper,)).fetchall()
    _require(approvals)
    latest, key, stamp, _, ordinary = approvals[0]
    if confirm is not None:
        prior_key, prior_stamp, started = confirm
        _require(key == prior_key and ordinary and stamp is not None and started <= stamp <= now
                 and (prior_stamp is None or prior_stamp == stamp))
    if outstanding and outstanding != [latest]:
        raise PaperReadBlocked("RC1_OPENING_VERIFICATION_REQUIRED")
    _current(latest, now, opening=True)
    recent = []
    progress = None
    for day, approval, verified, review, no_review in approvals:
        opened = closing_calendar(day).session_open(day).to_pydatetime()
        _require(not disputes.held(db, day))
        if verified is None:
            _require(no_review)
        elif verified > now:
            _require(day == latest and no_review
                     and opened + timedelta(minutes=1) <= now < verified < opened + paper_orders.OPENING_WINDOW)
        else:
            _require(opened <= verified <= now)
        selected = rc1_approval.load(db, paper, day, approval)
        observed = rc1_targets.Account.model_validate(selected.saved["proposal"]["account"])
        _require(observed.account == paper and observed.session == day)
        rc1_paper_state._opening(db, observed, selected, approval, verified, review)
        if verified is None:
            if day == latest:
                deadline = opened + paper_orders.OPENING_WINDOW
                _require(opened + timedelta(minutes=1) <= now < deadline)
                progress = selected.saved["preview_digest"], min(deadline, now + timedelta(minutes=6))
            continue
        for kind, result in db.execute(f"""
            SELECT kind, result FROM {execution.INTENTS}
            WHERE plan_request_id=%s ORDER BY client_order_id
        """, (selected.saved["request_id"],)):
            if result["status"] not in ("reconciled", "partial"):
                continue
            side = {"paper_exit": "sell", "paper_entry": "buy"}[kind]
            identity = sha256(("rc1-mobile-fill-v1/" + result["client_order_id"]).encode()).hexdigest()
            recent.append(dict(id=identity, day=str(day), side=side, symbol=_symbol(result["security_id"]),
                               shares=_number(Decimal(result["filled_shares"]))))
    if progress:
        digest, until = progress
        if _working(db, digest):
            raise OpeningInProgress(until)
    else:
        _require(not outstanding)
    if stamp is None or stamp > now:
        raise OpeningTransition(key, stamp, now)
    return recent
