"""Commands for an isolated rebuild planning database."""

import argparse
import json
import os
from pathlib import Path

import psycopg

from .postgres import initialize, record_missing_snapshot, run_close


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db", help="Create the offline planning tables")
    close = commands.add_parser("plan-close", help="Plan from a frozen closing snapshot")
    close.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    dsn = os.getenv("STOCKER_PLANNING_DSN")
    if not dsn:
        parser.error("set STOCKER_PLANNING_DSN to the isolated rebuild PostgreSQL database")

    with psycopg.connect(dsn) as connection:
        if args.command == "init-db":
            initialize(connection)
            return 0
        try:
            snapshot = args.snapshot.read_bytes()
        except FileNotFoundError:
            path_key = os.fsencode(os.path.abspath(args.snapshot))
            result = record_missing_snapshot(connection, path_key)
        else:
            result = run_close(connection, snapshot)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "planned" else 1


if __name__ == "__main__":
    raise SystemExit(main())
