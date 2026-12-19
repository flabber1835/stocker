"""Emit only the private display snapshot. Never start, authorize or modify trading."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from uuid import UUID

if __name__ == "__main__":
    os.umask(0o077)
    os.environ.clear()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg

from deploy import mobile_sources as sources, shadow_host
from deploy.shadow_host import private, require
from stocker_batch.alpaca_paper import PAPER_BINDINGS, PaperClient
from stocker_batch.json_fields import unique_keys

DIRECTORY = stat.S_IFDIR | 0o700
REGULAR = stat.S_IFREG | 0o600


def _file(path):
    private(path.parent, DIRECTORY)
    private(path, REGULAR)
    info = path.lstat()
    require(info.st_nlink == 1 and 0 < info.st_size <= 8192)


def _config(path):
    _file(path)
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    require(isinstance(data, dict) and type(data["version"]) is int and data["version"] == 1
            and data.keys() <= {"version", "paper", "shadow", "socket", "market"})
    paper, shadow = UUID(data["paper"]), UUID(data["shadow"])
    require(paper.int and shadow.int and paper != shadow
            and str(paper) == data["paper"] and str(shadow) == data["shadow"])
    require(re.fullmatch(r"/[a-zA-Z0-9_./-]+", data["socket"]))
    market = Path(data["market"]) if "market" in data else None
    require(market is None or market.is_absolute() and market.name == "mobile.env")
    return paper, shadow, Path(data["socket"]), market


def _account(path, paper):
    require(path is not None)
    _file(path)
    bindings = shadow_host.settings(path)
    require(bindings.keys() == set(PAPER_BINDINGS))
    key, secret, bound = (bindings[name] for name in PAPER_BINDINGS)
    require(bound == str(paper))
    return sources.account(PaperClient(key, secret, paper), paper)


def _database(socket, name, owner, observed):
    user, reader = {"planning": ("rc1_shadow", sources.plan), "paper": ("rc1_paper", sources.fills)}[name]
    private(socket, DIRECTORY)
    options = "-c default_transaction_read_only=on -c statement_timeout=3000 -c lock_timeout=500"
    with psycopg.connect(host=str(socket), dbname=name, user=user, options=options, connect_timeout=3) as db:
        db.read_only = True
        db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        require(db.info.host == str(socket) and db.execute("""
            SELECT current_database(), current_user, inet_server_addr() IS NULL,
                   current_setting('transaction_read_only')
        """).fetchone() == (name, user, True, "on"))
        return reader(db, owner, observed)


def _snapshot(paper, shadow, socket, market, *, clock):
    observed = clock()
    health = []

    def read(name, success, source, *args):
        try:
            value = source(*args)
        except sources.Stale:
            detail = "Stale"
        except Exception:
            # Provider and database exceptions may contain private identifiers.
            detail = "Unavailable"
        else:
            health.append(dict(name=name, ok=True, detail=success))
            return value
        health.append(dict(name=name, ok=False, detail=detail))
        return None

    account = read("PAPER account", "Observed", _account, market, paper)
    plan = read("Strategy", "Published", _database, socket, "planning", shadow, observed)
    fills = read("PAPER journal", "Verified openings", _database, socket, "paper", paper, observed)
    require(timedelta(0) <= clock() - observed < timedelta(seconds=90))
    return dict(version=1, observed=observed.isoformat(), account=account, plan=plan, fills=fills, health=health)


def _write(path, payload):
    if os.path.lexists(path):
        private(path, REGULAR)
        require(path.lstat().st_nlink == 1)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            os.fchmod(out.fileno(), 0o600)
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--output", type=Path)
    target.add_argument("--stdout", action="store_true")
    args = parser.parse_args(argv)
    try:
        paper, shadow, socket, market = _config(args.config)
        if args.output:
            directory = args.output.parent
            private(directory, DIRECTORY)
            require(args.output.name == "view.json" and directory not in (args.config.parent, socket)
                    and (market is None or directory != market.parent))
        snapshot = _snapshot(paper, shadow, socket, market, clock=lambda: datetime.now(timezone.utc))
        payload = (json.dumps(snapshot, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")
        if args.stdout:
            sys.stdout.buffer.write(payload)
        else:
            _write(args.output, payload)
        return 0
    except Exception:
        print("Mobile snapshot unavailable", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
