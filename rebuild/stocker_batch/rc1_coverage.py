"""Report identity evidence for a possible RC1 start without fetching or publishing."""

from datetime import date
from pathlib import Path

import psycopg

from . import rc1_collect, sentinel_checkpoints
from .planning import PlanningRefused, closing_calendar
from .ranking import MINIMUM_LEADERS


def inspect(dsn: str, day: date, path: Path | None, *, details: bool = False):
    try:
        calendar = closing_calendar(day)
        if not calendar.is_session(day):
            return dict(status="blocked", reason="INVALID_SESSION")
        _, verified, observations = rc1_collect.interval_claims(day, rc1_collect.read_intervals(path))
        with psycopg.connect(dsn) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY")
            sentinel_checkpoints.lock_offline(db)
            catalog, eligible = rc1_collect.inventory(db, day)
            earliest, short = rc1_collect.coverage(db, day, calendar, eligible, catalog, verified, observations)
        covered = len(eligible) - len(short)
        report = dict(session=str(day), status="inspected", eligible=len(eligible),
                      unresolved=sum(e.decision.status == "unresolved" for e in catalog.entries.values()),
                      price_start=str(calendar.sessions_window(day, -300).date[0]),
                      identity_start=str(earliest), covered=covered, short=len(short))
        if covered < MINIMUM_LEADERS:
            report.update(status="blocked", reason="RC1_LISTING_HISTORY_REQUIRED")
        if details:
            report["short_listings"] = [
                eligible[k].asset.model_dump(mode="json") |
                dict(supported_from=str(first) if first else None, reviewed=k in verified)
                for k, first in short.items()
            ]
        return report
    except PlanningRefused as error:
        return dict(status="blocked", reason=error.reason)
    except (ValueError, OSError, psycopg.Error):
        return dict(status="blocked", reason="RC1_COVERAGE_INVALID")
