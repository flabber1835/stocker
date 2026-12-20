"""Bounded, local-only supervision of the RC1 simulated evening."""

from datetime import datetime, time, timedelta
from enum import Enum
import json
import os
from pathlib import Path
import re
import sys
from time import sleep
from uuid import UUID

import psycopg

from . import rc1_daily, rc1_rehearsal, rc1_universe, sentinel_checkpoints
from .alpaca_data import MARKET_ZONE
from .planning import PlanningRefused, closing_calendar


RETRY = frozenset({
    "RC1_DISTRIBUTION_REVIEW_REQUIRED",
    "PAPER_BROKER_UNAVAILABLE",  # Read-only inventory check.
    "ALPACA_DATA_UNAVAILABLE", "RC1_FIGI_UNAVAILABLE", "RC1_FIGI_BUSY",
})
CAPTURE_BUSY = {"RC1_SHADOW_BUSY", "RC1_REPAIR_BACKUP_BUSY"}
DIAGNOSTICS = RETRY | CAPTURE_BUSY | {
    "PAPER_ACCOUNT_MISMATCH", "PAPER_ACCESS_DENIED", "ALPACA_DATA_ACCESS_DENIED",
    "ALPACA_DATA_BINDING_MISSING", "RC1_REHEARSAL_INVALID", "RC1_OPENING_UNRESOLVED",
    "RC1_DISTRIBUTION_DISCREPANCY", "RC1_SHADOW_CONFIGURATION_INVALID",
    "RC1_FIGI_ACCESS_DENIED", "RC1_FIGI_RESPONSE_INVALID",
    "RC1_INVENTORY_INVALID", "RC1_NO_ELIGIBLE_LISTINGS", "RC1_FIGI_DATE_INVALID",
    "ALPACA_CLOSE_NOT_READY", "RC1_CLOCK_INVALID", "RC1_DAILY_INVALID",
    "RC1_ACTION_CAPTURE_INVALID", "RC1_PRICE_CAPTURE_INVALID", "RC1_CAPTURE_CHANGED",
    "RC1_ACTION_CAPTURE_MISSING", "RC1_PRICE_CAPTURE_MISSING",
    "RC1_AUTO_REVIEW_REQUIRED", "RC1_ACTION_UNRESOLVED",
    "RC1_SEED_REVIEW_REQUIRED", "RC1_BILL_REVIEW_REQUIRED",
    "RC1_REVIEW_EVIDENCE_SAVED", "RC1_REVIEW_EVIDENCE_INVALID",
    "RC1_REPAIR_BACKUP_INVALID", "RC1_REPAIR_ORIGIN_INVALID",
}
INTERVAL = timedelta(minutes=5)
ATTEMPTS = 9


class Mode(Enum):
    MANUAL = "manual"
    AUTOMATIC = "run"
    LATE_REVIEW = "review"
    INVENTORY = "inventory"
    CAPTURE = "capture"


def _clock():
    return datetime.now(MARKET_ZONE)


def _configured(env):
    root = Path(env.get("STOCKER_RC1_DIRECTORY", ""))
    try:
        account = UUID(env.get("STOCKER_RC1_SHADOW_ACCOUNT", ""))
    except ValueError:
        return False
    return (account.int != 0 and root.is_absolute() and root.name == "captures"
            and re.fullmatch(r"/[A-Za-z0-9_./-]+", str(root)) and ".." not in root.parts
            and not any(key.startswith("PG") for key in env)
            and env.get("STOCKER_PLANNING_DSN") == f"postgresql://rc1_shadow@/planning?host={root.parent}/socket"
            and not env.get("STOCKER_PAPER_DSN") and not env.get("STOCKER_PAPER_COORDINATOR_DSN"))


class _InvalidClock(Exception):
    pass


def _checked_clock(clock):
    previous = None

    def read():
        nonlocal previous
        stamp = clock()
        if stamp.utcoffset() is None or previous is not None and stamp < previous:
            raise _InvalidClock()
        previous = stamp
        return stamp

    return read


def _review(env, now, clock):
    from . import rc1_auto_review

    try:
        with psycopg.connect(env["STOCKER_PLANNING_DSN"], autocommit=True, connect_timeout=5) as db:
            db.read_only = True
            outcome = rc1_auto_review.publish(db, Path(env["STOCKER_RC1_DIRECTORY"]), now.date(),
                                              UUID(env["STOCKER_RC1_SHADOW_ACCOUNT"]), clock=clock)
        return None if outcome in ("existing", "published") else "RC1_REVIEW_REQUIRED"
    except PlanningRefused as error:
        return error.reason if error.reason in DIAGNOSTICS else "RC1_REVIEW_REQUIRED"


def collection_pins(db, account, due, calendar, *, allow_empty=False):
    """Hold the rehearsal lock while checking the source of any missing receipts."""
    db.read_only = True
    rc1_rehearsal.lock_rehearsal(db)
    with db.transaction():
        sentinel_checkpoints.lock_offline(db)
        last, valid = db.execute("""
            SELECT max(session), bool_and(account=%s) FROM stocker_rebuild.rc1_publication
        """, (account,)).fetchone()
        if allow_empty and last is None and not db.execute(
                "SELECT 1 FROM stocker_rebuild.rc1_rehearsal LIMIT 1").fetchone():
            return None, {}
    if not last or not valid or last > due or not calendar.is_session(last):
        raise PlanningRefused("RC1_REPAIR_ORIGIN_INVALID", "Check the shadow origin and date")
    pins = rc1_daily.publication_pins(db)
    # A prepared opening pins its inputs even before its close publishes.
    for day, digest in db.execute("""
        SELECT r.session, CASE WHEN (r.account, r.request_id, r.plan_digest) =
                                    (p.account, p.request_id, p.plan_digest) THEN r.input_digest END
        FROM stocker_rebuild.rc1_rehearsal r
        JOIN stocker_rebuild.rc1_publication p ON p.session=%s
        WHERE r.session > p.session AND r.session <= %s
    """, (last, due)):
        pins[day] = digest or b""
    return last, pins


def receipt_pin(pins, day):
    pin = pins.get(day)
    if pin == b"":
        raise PlanningRefused("RC1_REPAIR_ORIGIN_INVALID", "Restore the original opening")
    return pin


def _pinned_inventory(dsn, account, day):
    """An automatic evening retry may verify the inventory but cannot issue a receipt."""
    with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as db:
        _, pins = collection_pins(db, account, day, closing_calendar(day), allow_empty=True)
        if receipt_pin(pins, day) is None:
            return False
        rc1_daily._inventory(db, day)
        return True


def retained_receipts(root, account, last, due, dates):
    from deploy import rc1_backup

    try:
        return rc1_backup.retained_receipts(root.parent, account, last, due, dates)
    except BlockingIOError:
        raise PlanningRefused("RC1_REPAIR_BACKUP_BUSY", "Retry after the backup completes") from None
    except (OSError, ValueError):
        raise PlanningRefused("RC1_REPAIR_BACKUP_INVALID", "Verify retained receipts") from None


def _restore_capture(dsn, root, account, day, now, *, lookup, clock):
    with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as db:
        last, pins = collection_pins(db, account, day, closing_calendar(day), allow_empty=True)
        pin = receipt_pin(pins, day)
        retained = retained_receipts(root, account, last, day, [day]) if lookup else {}
        if day in retained:
            rc1_daily.restore_receipt(db, root, day, retained[day], pin, now)
        elif pin is not None:
            rc1_daily.capture_day(db, root, day, now, clock=clock, expected=pin)
        else:
            return False
        return True


def supervise(env, *, clock=_clock, wait=sleep, inventory_only=False, capture_only=False, review_mode="manual"):
    """Compatibility entry point for direct callers. Only the five original selections are valid."""
    match inventory_only, capture_only, review_mode:
        case False, False, "manual":
            mode = Mode.MANUAL
        case False, False, "automatic":
            mode = Mode.AUTOMATIC
        case False, False, "late":
            mode = Mode.LATE_REVIEW
        case True, False, "manual":
            mode = Mode.INVENTORY
        case False, True, "manual":
            mode = Mode.CAPTURE
        case _:
            mode = None
    return run_job(env, mode, clock=clock, wait=wait)


def run_job(env, mode: Mode | None, *, clock=_clock, wait=sleep):
    day = None
    attempt = 0
    job = f"rc1-{mode.value}" if mode in (Mode.INVENTORY, Mode.CAPTURE, Mode.LATE_REVIEW) else "rc1-shadow"

    def event(status, reason=None):
        print(json.dumps(dict(job=job,
                              session=str(day), attempt=attempt,
                              status=status, reason=reason)), flush=True,
              file=sys.stderr if status == "alert" else sys.stdout)
        return int(status == "alert")

    try:
        clock = _checked_clock(clock)
        now = clock().astimezone(MARKET_ZONE)
        day = now.date()
        if not isinstance(mode, Mode):
            return event("alert", "RC1_SHADOW_CONFIGURATION_INVALID")
        if not closing_calendar(day).is_session(day):
            return event("skipped")
        if not _configured(env):
            return event("alert", "RC1_SHADOW_CONFIGURATION_INVALID")
        if mode is Mode.LATE_REVIEW:
            if now.time() < time(17, 40):
                return event("skipped")
            attempt = 1
            reason = _review(env, now, clock)
            return event("alert", reason) if reason else event("reviewed")
        start = datetime.combine(day, time(16, 16), MARKET_ZONE)
        deadline = datetime.combine(day, time(17), MARKET_ZONE)
        if mode is Mode.INVENTORY:
            start, deadline = datetime.combine(day, time(12, 30), MARKET_ZONE), start
        root = Path(env["STOCKER_RC1_DIRECTORY"])
        sealed = False
        backups = root.parent / "backups"
        checked = None
        dsn = env["STOCKER_PLANNING_DSN"]
        while start <= now < deadline:
            attempt += 1
            result = None
            retry = RETRY | CAPTURE_BUSY if mode is Mode.CAPTURE else RETRY
            # Both the reviewer and rehearsal verify a sealed receipt against
            # the complete dated catalog. Never refresh its inventory online.
            present = mode in (Mode.CAPTURE, Mode.AUTOMATIC) and rc1_daily.receipt_path(root, day).exists()
            if present:
                sealed = True
            elif mode is Mode.CAPTURE:
                try:
                    # Only a backup lookup can be reused. A retry may now have an opening pin.
                    generation = None
                    if os.path.lexists(backups):
                        info = backups.lstat()
                        generation = (info.st_dev, info.st_ino, info.st_ctime_ns)
                    account = UUID(env["STOCKER_RC1_SHADOW_ACCOUNT"])
                    lookup = generation is not None and generation != checked
                    if _restore_capture(dsn, root, account, day, now, lookup=lookup, clock=clock):
                        return event("captured")
                    checked = generation
                except PlanningRefused as error:
                    reason = error.reason if error.reason in DIAGNOSTICS else "RC1_DAILY_INVALID"
                    result = dict(status="blocked", reason=reason, session=str(day))
            if result is None and not sealed and mode in (Mode.CAPTURE, Mode.AUTOMATIC):
                try:
                    rc1_daily.require_repairable(root, day)
                    if mode is Mode.AUTOMATIC:
                        sealed = _pinned_inventory(dsn, UUID(env["STOCKER_RC1_SHADOW_ACCOUNT"]), day)
                except PlanningRefused as error:
                    reason = error.reason if error.reason in DIAGNOSTICS else "RC1_DAILY_INVALID"
                    result = dict(status="blocked", reason=reason, session=str(day))
                    retry = {"RC1_SHADOW_BUSY"}
            if result is None and not sealed:
                inventory = rc1_universe.refresh_summary(dsn, day)
                now = clock().astimezone(MARKET_ZONE)
                if now >= deadline:
                    return event("alert", "RC1_OUTSIDE_WINDOW")
                sealed = inventory.get("status") == "classified" and inventory.get("session") == day.isoformat()
                if not sealed:
                    if inventory.get("status") != "blocked":
                        return event("alert", "RC1_INVENTORY_INVALID")
                    result = dict(inventory, session=day.isoformat())
            if result is None and sealed:
                if mode is Mode.INVENTORY:
                    return event("classified")
                if mode is Mode.CAPTURE:
                    result = rc1_daily.run(dsn, root, day, now, account=UUID(env["STOCKER_RC1_SHADOW_ACCOUNT"]),
                                           clock=clock, verify_only=present)
                elif mode is Mode.MANUAL:
                    result = rc1_rehearsal.evening(dsn, env, now=now)
                elif mode is Mode.AUTOMATIC:
                    reason = _review(env, now, clock)
                    now = clock().astimezone(MARKET_ZONE)
                    if now >= deadline:
                        return event("alert", "RC1_OUTSIDE_WINDOW")
                    result = (dict(status="blocked", reason=reason, session=str(day)) if reason
                              else rc1_rehearsal.evening(dsn, env, now=now))
                else:
                    return event("alert", "RC1_SHADOW_CONFIGURATION_INVALID")
            if result.get("session") != day.isoformat():
                return event("alert", "RC1_SESSION_MISMATCH")
            success = "captured" if mode is Mode.CAPTURE else "projected"
            if result.get("status") == success:
                return event(success)
            reason = result.get("reason")
            if result.get("status") != "blocked" or reason not in retry:
                return event("alert", reason if reason in DIAGNOSTICS else "RC1_REVIEW_REQUIRED")
            if attempt >= ATTEMPTS:
                return event("alert", reason)
            later = clock()
            if later + INTERVAL >= deadline:
                return event("alert", reason)
            event("waiting", reason)
            wait(INTERVAL.total_seconds())
            wake = clock()
            if wake < later + INTERVAL:
                return event("alert", "RC1_CLOCK_INVALID")
            now = wake.astimezone(MARKET_ZONE)
        return event("alert", "RC1_OUTSIDE_WINDOW")
    except _InvalidClock:
        return event("alert", "RC1_CLOCK_INVALID")
    except Exception:
        # Provider responses, connection exceptions and validation errors can contain secrets.
        return event("alert", "RC1_JOB_FAILED")


if __name__ == "__main__":
    raise SystemExit(supervise(os.environ))
