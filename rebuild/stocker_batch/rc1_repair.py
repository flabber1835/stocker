"""Collect missing RC1 inputs. Replay remains a separate, offline operation."""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID

import psycopg

from . import rc1_daily, rc1_schedule, rc1_universe
from .alpaca_data import MARKET_ZONE
from .planning import PlanningRefused


MAX_OLDER = 5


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
        calendar, due = rc1_daily.completed_session(start)
        today = start.astimezone(MARKET_ZONE).date()
        with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as db:
            last, pins = rc1_schedule.collection_pins(db, account, due, calendar)
            result["through"] = str(due)
            older = [d for d in pins if d <= last and d < today]
            pending = list(calendar.sessions_in_range(last, due).date)[1:]
            older.extend(d for d in pending if d < today)
            dates = ([today] if today == due else []) + older
            attempts = 0
            retained = None
            for day in dates:
                now = clock()
                if now < start or now.astimezone(MARKET_ZONE).date() != today:
                    raise PlanningRefused("RC1_CLOCK_INVALID", "Restart collection on the correct date")
                try:
                    pin = rc1_schedule.receipt_pin(pins, day)
                    if rc1_daily.receipt_path(root, day).exists():
                        if day == due or pending and day == pending[0]:
                            rc1_daily.verify_day(db, root, day, expected=pin)
                        else:
                            rc1_daily.timer_check(db, root, day, pin, start)
                        continue
                    if day != today:
                        if attempts >= MAX_OLDER:
                            raise PlanningRefused("RC1_REPAIR_PENDING", "Continue the next bounded pass")
                        # An unavailable historical directory cannot consume the provider budget.
                        rc1_daily._inventory(db, day)
                        attempts += 1
                    if retained is None and os.path.lexists(root.parent / "backups"):
                        retained = rc1_schedule.retained_receipts(root, account, last, due, dates)
                    if retained and day in retained:
                        rc1_daily.restore_receipt(db, root, day, retained[day], pin, now)
                    elif day == today:
                        if day != last and pin is None:
                            rc1_daily.require_repairable(root, day)
                            inventory = rc1_universe.refresh_summary(dsn, today)
                            if inventory.get("status") != "classified" or inventory.get("session") != str(today):
                                raise PlanningRefused(inventory.get("reason", "RC1_INVENTORY_INVALID"),
                                                      "Check the same-day inventory")
                        rc1_daily.capture_day(db, root, day, now, clock=clock, expected=pin)
                    else:
                        rc1_daily.recover_day(db, root, day, now, clock=clock, expected=pin)
                    result["recovered"].append(str(day))
                except (PlanningRefused, OSError, ValueError, EOFError) as error:
                    reason = _reason(error)
                    if result["session"] is None or str(day) < result["session"]:
                        result.update(session=str(day), reason=reason)
                    if attempts >= MAX_OLDER or reason in {"RC1_REPAIR_BACKUP_INVALID", "RC1_REPAIR_BACKUP_BUSY"}:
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
