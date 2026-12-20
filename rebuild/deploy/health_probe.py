"""Bounded observations of the private RC1 host. No activation or provider calls."""

import argparse
from dataclasses import replace
from datetime import datetime, time
import json
import os
from pathlib import Path
import signal
import sys
from uuid import UUID

RELEASE = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    signal.alarm(15)
    os.environ.clear()
    sys.path.insert(0, str(RELEASE / "rebuild"))

import psycopg

from deploy import backup_status, health_units, shadow_host
from stocker_batch import rc1_daily
from stocker_batch.alpaca_data import MARKET_ZONE


NAMES = ("manager", "database", "timers", "services", "close", "backup", "opening", "issuers")


def _issuers(state):
    try:
        (state / shadow_host.ISSUER_WARNING).lstat()
    except FileNotFoundError:
        return True, "No maintenance warning"
    except OSError:
        return False, "Issuer status unavailable"
    return False, "Check issuer data"


def _latest(shadow):
    with psycopg.connect(shadow["STOCKER_PLANNING_DSN"], connect_timeout=3,
                         options="-c statement_timeout=2000 -c lock_timeout=1000") as db:
        db.read_only = True
        row = db.execute("""
            SELECT p.session FROM stocker_rebuild.rc1_publication p
            JOIN stocker_rebuild.rc1_panel m ON (m.session, m.digest)=(p.session, p.capture)
            JOIN stocker_sim.closing_equity e ON (e.session,e.plan_request_id)=(p.session,p.request_id)
            WHERE p.account=%s AND NOT EXISTS (
                SELECT 1 FROM stocker_rebuild.rc1_publication WHERE session > p.session)
        """, (UUID(shadow["STOCKER_RC1_SHADOW_ACCOUNT"]),)).fetchone()
        return row[0] if row else None


def _close(shadow, local, calendar, due):
    expected = {due}
    if due == local.date() and local.time() < time(17, 10):
        expected.add(calendar.previous_session(due).date())
    day = _latest(shadow)
    return (day in expected, str(day) if day else "no matching publication")


def _backup(state, revision, account, local, calendar, due):
    if due == local.date() and local.time() < time(17, 5):
        due = calendar.previous_session(due).date()
    if backup_status.current(state, revision, account, due, bounded=True):
        return True, str(due)
    if due == local.date() and local.time() < time(19, 25):
        return True, "pending until 19:25 New York"
    return False, f"check {due}"


def _opening(state, revision, now):
    from deploy import opening_watch, paper_host

    shadow, pin = shadow_host.inspect(RELEASE, state, revision)
    policy = paper_host._policy(state, revision, pin, shadow)
    if not policy.first <= now.date() <= policy.last:
        return False, "outside approved dates"
    days = opening_watch.due(policy, now)
    if not days:
        return True, "not yet due"
    day = days[-1]
    missing = opening_watch.check(state, replace(policy, first=day, last=day), now)
    if isinstance(missing, opening_watch.RestartRequired):
        return False, "supervised restart required"
    return missing is None, str(day)


def report(state, revision, opening, now):
    results = dict.fromkeys(NAMES, (False, "unavailable"))
    try:
        results.update(health_units.check(now, opening))
    except Exception:
        pass
    local = now.astimezone(MARKET_ZONE)
    if opening and results["opening"][0]:
        results["opening"] = (False, "opening evidence unavailable")
        try:
            results["opening"] = _opening(state, revision, local)
        except Exception:
            pass
    try:
        shadow = shadow_host.local_settings(RELEASE, state, revision)
        results["issuers"] = _issuers(state)
        calendar, due = rc1_daily.completed_session(local)
        results["backup"] = _backup(state, revision, shadow["STOCKER_RC1_SHADOW_ACCOUNT"], local, calendar, due)
        results["close"] = _close(shadow, local, calendar, due)
    except Exception:
        # Do not put paths, settings or raw private journal errors in the report.
        pass
    return [dict(name=name, ok=ok, detail=detail) for name, (ok, detail) in results.items()]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision")
    parser.add_argument("state", type=Path)
    parser.add_argument("--opening", action="store_true")
    args = parser.parse_args(argv)
    print(json.dumps(report(args.state, args.revision, args.opening, datetime.now(MARKET_ZONE))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
