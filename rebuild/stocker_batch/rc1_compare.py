"""Find the first recorded difference in each RC1 economic series."""

import argparse
from datetime import date
from decimal import Decimal
import json
import os

import psycopg

from . import execution, postgres, v3_cycle
from .planning import PlanningRefused, closing_calendar


def _require(condition):
    if not condition:
        raise PlanningRefused("RC1_COMPARISON_INCOMPLETE", "Check the two offline publication chains")


def _days(db, sessions):
    db.read_only = True
    db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    _require(not db.execute(f"SELECT {execution.PAPER_INITIALIZED_SQL} OR EXISTS "
                            f"(SELECT 1 FROM {execution.PAPER_ACCOUNT})").fetchone()[0])
    prior = None
    for day in sessions:
        row = db.execute(f"""
            SELECT p.request_id, p.plan_digest, p.account, p.capture, p.seed,
                   c.frozen_input->>'snapshot', e.equity
              FROM stocker_rebuild.rc1_publication p
              JOIN {postgres.TABLE} c USING (request_id)
              JOIN stocker_sim.closing_equity e ON (e.plan_request_id, e.session) = (p.request_id, p.session)
             WHERE p.session=%s
        """, (day,)).fetchone()
        _require(row)
        key, digest, account, capture, seed, snapshot, equity = row
        target = closing_calendar(day).next_session(day).date()
        plan = v3_cycle.approved(db, target, key, digest)
        frozen = json.loads(snapshot)
        _require(plan.get("action_account") == str(account) == frozen["action_account"]
                 and plan["close_session"] == str(day) and plan["source"] == "historical"
                 and len(capture) == 32 and plan["measurement_state"]["session"] == str(day))
        if prior is None:
            _require(seed is not None and seed == Decimal(frozen["prior"]["cash"])
                     and frozen["checkpoint_id"] == "origin"
                     and "prior_request_id" not in frozen and "action_parent" not in plan)
        else:
            _require(seed is None and (frozen["prior_request_id"], frozen["prior_digest"], account) == prior
                     and plan["action_parent"] == prior[0])
        prior = key, digest, account
        market = frozen["market"].copy()
        book = plan["shadow_book"].copy()
        yield dict(panel=capture.hex(), events=market.pop("events", []), market=market,
                   signals=frozen["signals"], cash=book.pop("cash"), claims=book.pop("claims"),
                   holdings=book.pop("holdings"), entries=book.pop("entries"), book=book,
                   exposure=plan["target_core_exposure"], shadow_nav=plan["shadow_nav"],
                   measurements=plan["measurement_state"], checkpoint=plan["sentinel_checkpoint_id"],
                   shadow_peak=plan["shadow_peak_nav"], equity=equity, deferred=plan.get("deferred", []))


def compare(reference: str, candidate: str, first: date, last: date):
    try:
        _require(reference and candidate and first <= last)
        calendar = closing_calendar(first)
        _require(calendar.is_session(first) and calendar.is_session(last))
        sessions = calendar.sessions_in_range(first, last).date
        changes = {}
        with psycopg.connect(reference, connect_timeout=5) as a, psycopg.connect(candidate, connect_timeout=5) as b:
            _require(a.info.dbname != b.info.dbname)
            for day, left, right in zip(sessions, _days(a, sessions), _days(b, sessions), strict=True):
                for key in left:
                    if key not in changes and left[key] != right[key]:
                        changes[key] = str(day)
        return dict(status="different" if changes else "matched", first=str(first), last=str(last),
                    sessions=len(sessions), first_difference=changes)
    except PlanningRefused as error:
        return dict(status="blocked", reason=error.reason)
    except (psycopg.Error, KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
        return dict(status="blocked", reason="RC1_COMPARISON_INVALID")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=date.fromisoformat)
    parser.add_argument("last", type=date.fromisoformat)
    args = parser.parse_args()
    result = compare(os.getenv("STOCKER_REFERENCE_DSN"), os.getenv("STOCKER_PLANNING_DSN"), args.first, args.last)
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(int(result["status"] != "matched"))
