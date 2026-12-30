"""Offline, disconnected publication and restore. Invoke with isolated Linux Python -IB."""

import argparse
import json
import os
from pathlib import Path
import resource
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aegis_backup import archive
from stocker_batch.aegis_books import require


def _offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "urllib.Request"):
        raise ValueError("Offline verification only")


def execute(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    split = commands.add_parser("split", allow_abbrev=False)
    split.add_argument("source", type=Path)
    split.add_argument("source_sha256")
    split.add_argument("lineage")
    split.add_argument("shared", type=Path)
    split.add_argument("private", type=Path)
    for action in ("warm", "recover"):
        restore = commands.add_parser(action, allow_abbrev=False)
        restore.add_argument("shared", type=Path)
        restore.add_argument("shared_sha256")
        restore.add_argument("lineage")
        if action == "recover":
            restore.add_argument("private", type=Path)
            restore.add_argument("account_sha256")
        restore.add_argument("--retain", type=Path)
        restore.add_argument("--pg-bin", type=Path)
    args = parser.parse_args(argv)
    if args.command == "split":
        return archive.split(args.source, args.source_sha256, args.lineage, args.shared, args.private)
    kwargs = dict(retain=args.retain, binaries=args.pg_bin)
    if args.command == "recover":
        kwargs.update(private=args.private, account=args.account_sha256)
    return archive.restore(args.shared, args.shared_sha256, args.lineage, **kwargs)


def main(argv):
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        require(__debug__ and sys.flags.isolated and sys.flags.dont_write_bytecode
                and os.getuid() == os.geteuid() != 0
                and not any(k.startswith(("PG", "APCA_", "ALPACA_", "STOCKER_")) for k in os.environ))
        sys.addaudithook(_offline)
        result = execute(argv)
    except Exception:
        print('{"status":"failed","trading_enabled":false}')
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
