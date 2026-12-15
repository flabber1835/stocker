"""Inspect or accept native RC1 origin files without provider access."""

import argparse
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import zlib

import psycopg

from . import rc1_collect
from .planning import PlanningRefused


def run(dsn: str, root: Path, day: date, intervals: Path | None, accept: str | None, now: datetime):
    invalid = dict(status="blocked", reason="RC1_IMPORT_INVALID")
    try:
        if (not dsn or not root.is_absolute() or not root.is_dir()
                or accept is not None and not re.fullmatch("[0-9a-f]{64}", accept)):
            return invalid
        return rc1_collect.collect(dsn, root, day, now, intervals=rc1_collect.read_intervals(intervals),
                                   import_panel=accept or "inspect")
    except PlanningRefused as error:
        return dict(status="blocked", reason=error.reason)
    except (ValueError, OSError, EOFError, zlib.error, psycopg.Error, KeyError, TypeError, AttributeError):
        return invalid


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=date.fromisoformat)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--intervals", type=Path)
    parser.add_argument("--accept", metavar="PANEL_SHA256")
    args = parser.parse_args()
    result = run(os.getenv("STOCKER_PLANNING_DSN"), args.directory, args.session, args.intervals,
                 args.accept, datetime.now(timezone.utc))
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(int(result["status"] == "blocked"))
