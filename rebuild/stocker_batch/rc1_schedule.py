"""Bounded, local-only supervision of the RC1 simulated evening."""

from datetime import datetime, time, timedelta
import json
import os
from pathlib import Path
import re
import sys
from time import sleep
from uuid import UUID

from . import rc1_daily, rc1_rehearsal, rc1_universe
from .alpaca_data import MARKET_ZONE
from .planning import closing_calendar


RETRY = frozenset({
    "RC1_DISTRIBUTION_REVIEW_REQUIRED",
    "PAPER_BROKER_UNAVAILABLE",  # Read-only inventory check.
    "ALPACA_DATA_UNAVAILABLE", "RC1_FIGI_UNAVAILABLE", "RC1_FIGI_BUSY",
})
DIAGNOSTICS = RETRY | {
    "PAPER_ACCOUNT_MISMATCH", "PAPER_ACCESS_DENIED", "ALPACA_DATA_ACCESS_DENIED",
    "ALPACA_DATA_BINDING_MISSING", "RC1_REHEARSAL_INVALID", "RC1_OPENING_UNRESOLVED",
    "RC1_DISTRIBUTION_DISCREPANCY", "RC1_SHADOW_CONFIGURATION_INVALID",
    "RC1_FIGI_ACCESS_DENIED", "RC1_FIGI_RESPONSE_INVALID",
    "RC1_INVENTORY_INVALID", "RC1_NO_ELIGIBLE_LISTINGS", "RC1_FIGI_DATE_INVALID",
    "ALPACA_CLOSE_NOT_READY", "RC1_CLOCK_INVALID", "RC1_DAILY_INVALID",
    "RC1_ACTION_CAPTURE_INVALID", "RC1_PRICE_CAPTURE_INVALID", "RC1_CAPTURE_CHANGED",
    "RC1_ACTION_CAPTURE_MISSING", "RC1_PRICE_CAPTURE_MISSING",
}
INTERVAL = timedelta(minutes=5)
ATTEMPTS = 9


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


def supervise(env, *, clock=_clock, wait=sleep, inventory_only=False, capture_only=False):
    day = None
    attempt = 0
    job = "rc1-inventory" if inventory_only else "rc1-capture" if capture_only else "rc1-shadow"

    def event(status, reason=None):
        print(json.dumps(dict(job=job,
                              session=str(day), attempt=attempt,
                              status=status, reason=reason)), flush=True,
              file=sys.stderr if status == "alert" else sys.stdout)
        return int(status == "alert")

    try:
        first = clock()
        if first.utcoffset() is None:
            return event("alert", "RC1_CLOCK_INVALID")
        now = first.astimezone(MARKET_ZONE)
        day = now.date()
        if not closing_calendar(day).is_session(day):
            return event("skipped")
        if not _configured(env) or (capture_only and inventory_only):
            return event("alert", "RC1_SHADOW_CONFIGURATION_INVALID")
        start = datetime.combine(day, time(16, 16), MARKET_ZONE)
        deadline = datetime.combine(day, time(17), MARKET_ZONE)
        if inventory_only:
            start, deadline = datetime.combine(day, time(12, 30), MARKET_ZONE), start
        root = Path(env["STOCKER_RC1_DIRECTORY"])
        sealed = False
        dsn = env["STOCKER_PLANNING_DSN"]
        while start <= now < deadline:
            attempt += 1
            if capture_only and rc1_daily.receipt_path(root, day).exists():
                sealed = True
            if not sealed:
                inventory = rc1_universe.refresh_summary(dsn, day)
                after = clock()
                if after.utcoffset() is None or after < now:
                    return event("alert", "RC1_CLOCK_INVALID")
                now = after.astimezone(MARKET_ZONE)
                if now >= deadline:
                    return event("alert", "RC1_OUTSIDE_WINDOW")
                sealed = inventory.get("status") == "classified" and inventory.get("session") == day.isoformat()
                if not sealed:
                    if inventory.get("status") != "blocked":
                        return event("alert", "RC1_INVENTORY_INVALID")
                    result = dict(inventory, session=day.isoformat())
            if sealed and inventory_only:
                return event("classified")
            if sealed:
                if capture_only:
                    result = rc1_daily.run(dsn, root, day, now, clock=clock)
                else:
                    result = rc1_rehearsal.evening(dsn, env, now=now)
            if result.get("session") != day.isoformat():
                return event("alert", "RC1_SESSION_MISMATCH")
            success = "captured" if capture_only else "projected"
            if result.get("status") == success:
                return event(success)
            reason = result.get("reason")
            if result.get("status") != "blocked" or reason not in RETRY:
                return event("alert", reason if reason in DIAGNOSTICS else "RC1_REVIEW_REQUIRED")
            if attempt >= ATTEMPTS:
                return event("alert", reason)
            later = clock()
            if later.utcoffset() is None or later < now:
                return event("alert", "RC1_CLOCK_INVALID")
            if later + INTERVAL >= deadline:
                return event("alert", reason)
            event("waiting", reason)
            wait(INTERVAL.total_seconds())
            wake = clock()
            if wake.utcoffset() is None or wake < later + INTERVAL:
                return event("alert", "RC1_CLOCK_INVALID")
            now = wake.astimezone(MARKET_ZONE)
        return event("alert", "RC1_OUTSIDE_WINDOW")
    except Exception:
        # Provider responses, connection exceptions and validation errors can contain secrets.
        return event("alert", "RC1_JOB_FAILED")


if __name__ == "__main__":
    raise SystemExit(supervise(os.environ))
