"""Command-line adapters for RC1 planning and simulation jobs."""

from datetime import date
import json
import os
from pathlib import Path


def register(commands):
    history = commands.add_parser("rc1-history-coverage", help="Inspect offline listing coverage without fetching")
    history.add_argument("session", type=date.fromisoformat)
    history.add_argument("--intervals", type=Path)
    history.add_argument("--details", action="store_true")
    history.set_defaults(rc1_handler=_history)

    classify = commands.add_parser("refresh-rc1-universe", help="Classify active US listings for offline RC1")
    classify.add_argument("session", type=date.fromisoformat)
    classify.set_defaults(rc1_handler=_classify)

    evening = commands.add_parser("rc1-shadow-evening", help="Rehearse today's completed exchange session offline")
    evening.set_defaults(rc1_handler=_evening)

    rehearse = commands.add_parser("rehearse-rc1", help="Replay an offline session with simulated fills")
    rehearse.add_argument("session", type=date.fromisoformat)
    rehearse.add_argument("account")
    rehearse.add_argument("directory", type=Path)
    rehearse.add_argument("review", type=Path)
    rehearse.set_defaults(rc1_handler=_rehearse)

    project = commands.add_parser("project-rc1-close", help="Project a collected RC1 simulation")
    project.add_argument("session", type=date.fromisoformat)
    project.add_argument("account")
    project.add_argument("--cash")
    project.set_defaults(rc1_handler=_project)

    collect = commands.add_parser("collect-rc1-close", help="Collect an offline RC1 closing panel")
    collect.add_argument("session", type=date.fromisoformat)
    collect.add_argument("directory", type=Path)
    collect.add_argument("--intervals", type=Path)
    collect.set_defaults(rc1_handler=_collect)


def _report(result, *success):
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in success else 1


def _history(dsn, args):
    from .rc1_coverage import inspect

    return _report(inspect(dsn, args.session, args.intervals, details=args.details), "inspected")


def _classify(dsn, args):
    from .rc1_universe import refresh_summary

    return _report(refresh_summary(dsn, args.session), "classified")


def _evening(dsn, args):
    from .rc1_rehearsal import evening

    return _report(evening(dsn, os.environ), "projected", "skipped")


def _rehearse(dsn, args):
    from .rc1_rehearsal import run

    return _report(run(dsn, args.session, args.account, args.directory, args.review), "projected")


def _project(dsn, args):
    from .rc1_project import run

    return _report(run(dsn, args.session, args.account, args.cash), "projected")


def _collect(dsn, args):
    from .rc1_collect import run

    return _report(run(dsn, args.directory, args.session, args.intervals), "collected", "reused")
