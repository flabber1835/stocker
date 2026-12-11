"""Commands for the Stocker rebuild."""

import argparse
from datetime import date
import json
import os
from pathlib import Path

import psycopg

from . import execution, simulator
from .postgres import initialize, record_unavailable_snapshot, run_close


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db", help="Create the planning, execution and simulator tables")
    close = commands.add_parser("plan-close", help="Plan from a frozen closing snapshot")
    close.add_argument("snapshot", type=Path)
    morning = commands.add_parser("simulate-open", help="Execute a saved order in the simulator")
    morning.add_argument("session", type=date.fromisoformat)
    commands.add_parser("observe-paper", help="Read the bound Alpaca PAPER account once")
    args = parser.parse_args()
    if args.command == "observe-paper":
        from .alpaca_paper import observe_paper

        result = observe_paper()
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] == "observed" else 1

    dsn = os.getenv("STOCKER_PLANNING_DSN")
    if not dsn:
        parser.error("set STOCKER_PLANNING_DSN to the isolated rebuild PostgreSQL database")

    if args.command == "simulate-open":
        result = execution.run_simulated_open(dsn, args.session)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] in {"reconciled", "no_trade"} else 1

    with psycopg.connect(dsn) as connection:
        if args.command == "init-db":
            initialize(connection)
            execution.initialize(connection)
            simulator.initialize(connection)
            return 0
        try:
            snapshot = args.snapshot.read_bytes()
        except OSError as error:
            path_key = os.fsencode(os.path.abspath(args.snapshot))
            result = record_unavailable_snapshot(connection, path_key, missing=isinstance(error, FileNotFoundError))
        else:
            result = run_close(connection, snapshot)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "planned" else 1


if __name__ == "__main__":
    raise SystemExit(main())
