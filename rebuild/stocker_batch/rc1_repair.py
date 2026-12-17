"""Collect missing RC1 inputs. Replay remains a separate, offline operation."""

from datetime import datetime
import json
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
            # A successful publication can precede the daily receipt. Only the
            # exact staged inputs can complete it, even after an overnight outage.
            seed, pinned = db.execute("""
                SELECT p.seed IS NOT NULL, r.input_digest IS NOT NULL
                FROM stocker_rebuild.rc1_publication p
                LEFT JOIN stocker_rebuild.rc1_rehearsal r ON r.session=p.session AND r.account=p.account
                WHERE p.session=%s
            """, (last,)).fetchone()
            older = [d for d in calendar.sessions_in_range(last, due).date if d < today and (d > last or not seed)]
            dates = ([today] if today == due else []) + older
            attempts = 0
            for day in dates:
                now = clock()
                if now < start or now.astimezone(MARKET_ZONE).date() != today:
                    raise PlanningRefused("RC1_CLOCK_INVALID", "Restart collection on the correct date")
                try:
                    if rc1_daily.receipt_path(root, day).exists():
                        rc1_daily.verify_day(db, root, day)
                        continue
                    if day == last and not seed and not pinned:
                        raise PlanningRefused("RC1_REPAIR_ORIGIN_INVALID", "Restore the original opening")
                    if day == today and day != last:
                        inventory = rc1_universe.refresh_summary(dsn, today)
                        if inventory.get("status") != "classified" or inventory.get("session") != str(today):
                            raise PlanningRefused(inventory.get("reason", "RC1_INVENTORY_INVALID"),
                                                  "Check the same-day inventory")
                    if day == today:
                        rc1_daily.capture_day(db, root, day, now, clock=clock)
                    else:
                        if attempts >= MAX_OLDER:
                            raise PlanningRefused("RC1_REPAIR_PENDING", "Continue the next bounded pass")
                        # An unavailable historical directory cannot consume the provider budget.
                        rc1_daily._inventory(db, day)
                        attempts += 1
                        rc1_daily.recover_day(db, root, day, now, clock=clock)
                    result["recovered"].append(str(day))
                except (PlanningRefused, OSError, ValueError, EOFError) as error:
                    if result["session"] is None or str(day) < result["session"]:
                        result.update(session=str(day), reason=_reason(error))
                    if attempts >= MAX_OLDER:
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
