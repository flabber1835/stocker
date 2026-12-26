"""Collect missing Testudo observations against the original dated inventories."""

from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
import re

from . import rc1_daily, rc1_rehearsal, rc1_repair, rc1_schedule, sentinel_checkpoints
from .alpaca_data import MARKET_ZONE
from .planning import PlanningRefused
from .postgres import canonical_json


def _guard(db):
    if not db.read_only or not db.autocommit:
        raise ValueError("require a private read-only collector connection")
    rc1_rehearsal.lock_rehearsal(db)
    with db.transaction():
        sentinel_checkpoints.lock_offline(db)
        if db.execute("""
            SELECT EXISTS (SELECT FROM stocker_rebuild.rc1_rehearsal)
                OR EXISTS (SELECT FROM stocker_rebuild.rc1_publication)
        """).fetchone()[0]:
            raise PlanningRefused("TESTUDO_REPAIR_CONFLICT", "Require a separate Testudo collector")


def _missing(root, day, retained):
    expected = retained.get(f"daily/{day}.json")
    present = rc1_daily.receipt_path(root, day).exists()
    if expected and (not present or sha256(rc1_daily._receipt_bytes(root, day)).hexdigest() != expected):
        raise PlanningRefused("TESTUDO_RESTORE_REQUIRED", "Restore the sealed observation")
    return not present


def prepare_review(db, root, *, close, predecessor, retained, now):
    """Prepare owner review of the first unresolved date, without requesting a provider."""
    _guard(db)
    calendar, due = rc1_daily.completed_session(now)
    if not calendar.is_session(close) or not re.fullmatch("[a-f0-9]{64}", predecessor):
        raise ValueError("invalid Testudo predecessor")
    day = calendar.next_session(close).date()
    if day > due or day >= now.astimezone(MARKET_ZONE).date():
        raise ValueError("require a prior completed session")
    _, catalog = rc1_daily._inventory(db, day)
    receipt = None
    if not _missing(root, day, retained):
        _, digest = rc1_daily.verified_receipt(db, root, day, now=now)
        receipt = digest.hex()
    return canonical_json(dict(schema="testudo-recovery-review/1", predecessor=predecessor,
                               session=str(day), catalog=catalog, receipt=receipt))


def _approved(report, approval_sha256):
    if sha256(report).hexdigest() != approval_sha256:
        raise PlanningRefused("TESTUDO_OWNER_REVIEW_REQUIRED", "Review the dated Testudo recovery evidence")


def manual_capture(db, root, *, close, predecessor, retained, approval_sha256, authorize, clock):
    """Only the owner's missing-day approval allows one retrospective collection."""
    now = clock()
    report = prepare_review(db, root, close=close, predecessor=predecessor, retained=retained, now=now)
    _approved(report, approval_sha256)
    day = rc1_daily.completed_session(now)[0].next_session(close).date()
    if not _missing(root, day, retained):
        raise ValueError("require a missing receipt")
    authorize()
    rc1_daily.recover_day(db, root, day, now, clock=clock)
    return prepare_review(db, root, close=close, predecessor=predecessor, retained=retained, now=clock())


def require_approval(collector, captures, *, close, predecessor, day, receipt, approval_sha256):
    """Bind release to the actual recovered bytes subsequently checked by the rolling worker."""
    raw = rc1_daily._receipt_bytes(captures, day)
    item = rc1_daily.Receipt.model_validate_json(raw)
    if item.session != day or item.encode() != raw or sha256(raw).digest() != receipt:
        raise ValueError("Testudo receipt changed")
    if item.version == "rc1-daily-recovered-1":
        now = datetime.now(timezone.utc)
        if day != rc1_daily.completed_session(now)[0].next_session(close).date():
            raise ValueError("require the next Testudo session")
        if not approval_sha256:
            raise PlanningRefused("TESTUDO_OWNER_REVIEW_REQUIRED", "Review the recovered receipt")
        report = prepare_review(collector, captures, close=close, predecessor=predecessor,
                                retained={f"daily/{day}.json": receipt.hex()}, now=now)
        _approved(report, approval_sha256)
    elif approval_sha256 is not None:
        raise ValueError("unexpected Testudo review for a native receipt")


def repair(db, root: Path, *, close: date, retained: dict[str, str], authorize, clock):
    """One bounded pass after a verified close. The caller owns the isolated connection."""
    _guard(db)
    clock = rc1_schedule._checked_clock(clock)
    start = clock()
    calendar, due = rc1_daily.completed_session(start)
    today = start.astimezone(MARKET_ZONE).date()
    if close > due or not calendar.is_session(close):
        raise PlanningRefused("TESTUDO_REPAIR_CONFLICT", "Check the verified Testudo close")
    pending = list(calendar.sessions_in_range(close, due).date)[1:]
    recovered, blocked = [], {}
    for day in reversed(pending):
        try:
            missing = _missing(root, day, retained)
            if day != today:
                if missing or rc1_daily.Receipt.model_validate_json(
                        rc1_daily._receipt_bytes(root, day)).version == "rc1-daily-recovered-1":
                    blocked[day] = "TESTUDO_OWNER_REVIEW_REQUIRED"
                continue
            if not missing:
                continue
            rc1_daily.require_repairable(root, day)
            rc1_daily._inventory(db, day)
            authorize()
            now = clock()
            if now.astimezone(MARKET_ZONE).date() != today:
                raise PlanningRefused("RC1_CLOCK_INVALID", "Restart collection on the correct date")
            rc1_daily.capture_day(db, root, day, now, clock=clock)
            recovered.append(str(day))
        except (PlanningRefused, OSError, ValueError, EOFError) as error:
            blocked[day] = rc1_repair._reason(error)
    first = min(blocked, default=None)
    return dict(status="blocked" if blocked else "complete", recovered=recovered, through=str(due),
                reason=blocked.get(first), session=str(first) if first else None)
