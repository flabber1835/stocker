"""Collect missing RC1 inputs. Replay remains a separate, offline operation."""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID

import psycopg

from . import rc1_daily, rc1_rehearsal, rc1_schedule, rc1_universe, sentinel_checkpoints
from .alpaca_data import MARKET_ZONE, SIP_DELAY
from .planning import PlanningRefused, closing_calendar


MAX_OLDER = 5


def _due(now):
    day = now.date()
    calendar = closing_calendar(day)
    last = calendar.date_to_session(day, direction="previous").date()
    if now < calendar.session_close(last).to_pydatetime() + SIP_DELAY:
        last = calendar.previous_session(last).date()
    return calendar, last


def _reason(error):
    if isinstance(error, PlanningRefused) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,79}", error.reason):
        return error.reason
    return "RC1_COLLECTION_REPAIR_FAILED"


def repair(env, *, clock=rc1_schedule._clock):
    """One bounded pass. No credentials, raw exceptions or provider payloads in the result."""
    result = dict(status="blocked", session=None, recovered=[], reason=None)
    try:
        if not rc1_schedule._configured(env):
            raise PlanningRefused("RC1_SHADOW_CONFIGURATION_INVALID", "Check the shadow settings")
        dsn = env["STOCKER_PLANNING_DSN"]
        account = UUID(env["STOCKER_RC1_SHADOW_ACCOUNT"])
        root = Path(env["STOCKER_RC1_DIRECTORY"])
        start = clock()
        if start.utcoffset() is None:
            raise PlanningRefused("RC1_CLOCK_INVALID", "Require an aware clock")
        today = start.astimezone(MARKET_ZONE).date()
        calendar, due = _due(start.astimezone(MARKET_ZONE))
        with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as db:
            db.read_only = True
            rc1_rehearsal.lock_rehearsal(db)
            with db.transaction():
                sentinel_checkpoints.lock_offline(db)
                last, valid = db.execute("""
                    SELECT max(session), bool_and(account=%s) FROM stocker_rebuild.rc1_publication
                """, (account,)).fetchone()
            if not last or not valid or last > due or not calendar.is_session(last):
                raise PlanningRefused("RC1_REPAIR_ORIGIN_INVALID", "Check the shadow origin and date")
            result["through"] = str(due)
            pins = rc1_daily.publication_pins(db)
            older = [d for d in pins if d < today]
            older.extend(d for d in calendar.sessions_in_range(last, due).date if last < d < today)
            dates = ([today] if today == due else []) + older
            # A prepared opening pins its inputs even before its close publishes.
            for day, digest in db.execute("""
                SELECT r.session, CASE WHEN (r.account, r.request_id, r.plan_digest) =
                                            (p.account, p.request_id, p.plan_digest) THEN r.input_digest END
                FROM stocker_rebuild.rc1_rehearsal r
                JOIN stocker_rebuild.rc1_publication p ON p.session=%s
                WHERE r.session > p.session AND r.session <= %s
            """, (last, due)):
                pins[day] = digest or b""
            attempts = 0
            retained = None
            for day in dates:
                now = clock()
                if now < start or now.astimezone(MARKET_ZONE).date() != today:
                    raise PlanningRefused("RC1_CLOCK_INVALID", "Restart collection on the correct date")
                try:
                    pin = pins.get(day)
                    if pin == b"":
                        raise PlanningRefused("RC1_REPAIR_ORIGIN_INVALID", "Restore the original opening")
                    if rc1_daily.receipt_path(root, day).exists():
                        rc1_daily.verify_day(db, root, day, expected=pin)
                        continue
                    if day != today:
                        if attempts >= MAX_OLDER:
                            raise PlanningRefused("RC1_REPAIR_PENDING", "Continue the next bounded pass")
                        # An unavailable historical directory cannot consume the provider budget.
                        rc1_daily._inventory(db, day)
                        attempts += 1
                    if retained is None and os.path.lexists(root.parent / "backups"):
                        from deploy import rc1_backup

                        try:
                            retained = rc1_backup.retained_receipts(root.parent, account, last, due, dates)
                        except (OSError, ValueError):
                            raise PlanningRefused("RC1_REPAIR_BACKUP_INVALID", "Verify retained receipts") from None
                    if retained and day in retained:
                        rc1_daily.restore_receipt(db, root, day, retained[day], pin, now)
                    elif day == today:
                        if day != last and pin is None:
                            inventory = rc1_universe.refresh_summary(dsn, today)
                            if inventory.get("status") != "classified" or inventory.get("session") != str(today):
                                raise PlanningRefused(inventory.get("reason", "RC1_INVENTORY_INVALID"),
                                                      "Check the same-day inventory")
                        rc1_daily.capture_day(db, root, day, now, clock=clock, expected=pin)
                    else:
                        rc1_daily.recover_day(db, root, day, now, clock=clock, expected=pin)
                    result["recovered"].append(str(day))
                except (PlanningRefused, OSError, ValueError, EOFError) as error:
                    if result["session"] is None or str(day) < result["session"]:
                        result.update(session=str(day), reason=_reason(error))
                    if attempts >= MAX_OLDER or _reason(error) == "RC1_REPAIR_BACKUP_INVALID":
                        break
        if not result["reason"]:
            result["status"] = "complete"
    except Exception as error:
        result["reason"] = _reason(error)
    return result


def run(env):
    result = repair(env)
    failed = result["status"] != "complete"
    print(json.dumps(result, sort_keys=True), file=sys.stderr if failed else sys.stdout)
    return int(failed)
