"""Offline, disconnected publication and restore. Invoke with isolated Linux Python -IB."""

import argparse
import json
import os
from pathlib import Path
import resource
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aegis_backup import archive, archive_commit, archive_lock
from stocker_batch.aegis_books import require


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("Invalid offline command")


def _offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "urllib.Request"):
        raise ValueError("Offline verification only")


def execute(argv, progress=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    inventory = commands.add_parser("inventory", allow_abbrev=False)
    inventory.add_argument("shared", type=Path)
    inventory.add_argument("private", type=Path, nargs="?")
    for action in ("split", "market", "warm", "recover", "export-shared"):
        cmd = commands.add_parser(action, allow_abbrev=False)
        if action in ("split", "market"):
            cmd.add_argument("source", type=Path)
            cmd.add_argument("source_sha256")
            cmd.add_argument("lineage")
            cmd.add_argument("shared", type=Path)
            if action == "split":
                cmd.add_argument("private", type=Path)
        else:
            cmd.add_argument("shared", type=Path)
            cmd.add_argument("shared_sha256")
            cmd.add_argument("lineage")
            if action == "recover":
                cmd.add_argument("private", type=Path)
                cmd.add_argument("account_sha256")
                cmd.add_argument("source_sha256")
            if action == "export-shared":
                cmd.add_argument("output", type=Path)
            else:
                cmd.add_argument("--retain", type=Path)
        cmd.add_argument("--pg-bin", type=Path)
    args = parser.parse_args(argv)
    if progress is not None:
        progress.update(phase=args.command)
    if args.command == "inventory":
        return archive_commit.inventory(args.shared, args.private)
    if args.command in ("split", "market"):
        return archive.split(args.source, args.source_sha256, args.lineage, args.shared,
                             getattr(args, "private", None), binaries=args.pg_bin, progress=progress)
    if args.command == "export-shared":
        return archive.transfer(args.shared, args.shared_sha256, args.lineage, args.output, binaries=args.pg_bin)
    kwargs = dict(retain=args.retain, binaries=args.pg_bin)
    if args.command == "recover":
        kwargs.update(private=args.private, account=args.account_sha256, source=args.source_sha256)
    return archive.restore(args.shared, args.shared_sha256, args.lineage, **kwargs)


def main(argv):
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    progress = dict(phase="environment")
    try:
        require(__debug__ and sys.flags.isolated and sys.flags.dont_write_bytecode
                and os.getuid() == os.geteuid() != 0
                and not any(k.startswith(("PG", "APCA_", "ALPACA_", "STOCKER_")) for k in os.environ))
        sys.addaudithook(_offline)
        progress.update(phase="lock")
        with archive_lock.exclusive():
            progress.update(phase="arguments")
            result = execute(argv, progress)
    except (Exception, KeyboardInterrupt):
        print(json.dumps(dict(status="failed", trading_enabled=False, **progress), separators=(",", ":")))
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 2 if result.get("attention") else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
