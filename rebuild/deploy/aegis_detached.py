"""Recover and verify a daily chain away from the active account, with no order operations."""

import argparse
from datetime import date
import json
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deploy import aegis_cold_journal as cold, aegis_cold_seed as source, aegis_daily as daily
from stocker_batch import aegis_journal as ledger
from stocker_batch.aegis_books import require


def _compare(path, restored, names, later, extras):
    if path.name in names:
        require(ledger.read(path) == ledger.read(restored / path.name))
        return
    require(extras is not None)
    if re.fullmatch("tmp[a-z0-9_]{8}", path.name):
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and info.st_nlink == 1 and not info.st_mode & 0o077)
        extras["temporary_files"] += 1
        return
    require(restored.name == "context" and path.name in later)
    digest = ledger.digest(ledger.read(path))
    require(extras["uncommitted"].setdefault(path.name, digest) == digest)


def recover(db, root, seed, actions, due, expected, archive, original, *, forensic=False):
    """Accept only a complete native replay with the separately supplied lineage."""
    cold._directory(root.parent)
    cold._directory(archive)
    require(not os.path.lexists(root) and root.resolve() == root and root != daily.WORK
            and not any(root.is_relative_to(p) for p in (archive, original))
            and due > daily.FIRST and re.fullmatch("[a-f0-9]{64}", expected))
    with TemporaryDirectory(dir=root.parent) as name:
        work = Path(name) / "detached"
        tip, _ = cold.build(work, db, daily.SNAPSHOT, seed, actions, archive / "context", due, forensic=forensic)
        require(tip.lineage == expected)
        later = {f"{d}.json" for d in daily.testudo_ingest.sessions(db) if d > due} if forensic else set()
        extras = dict(temporary_files=0, uncommitted={}, later_receipts=len(later)) if forensic else None
        for folder in ("history", "context"):
            restored = work / folder
            retained = archive / folder
            cold._directory(retained)
            names = {p.name for p in restored.iterdir()}
            files = list(retained.iterdir())
            require(names <= {p.name for p in files})
            for p in files:
                _compare(p, restored, names, later, extras)
            if os.path.lexists(original / folder):
                cold._directory(original / folder)
                files = (original / folder).iterdir() if forensic else (original / folder).glob("*.json")
                for p in files:
                    _compare(p, restored, names, later, extras)
        require(not os.path.lexists(root))
        work.rename(root)
    result = dict(session=str(due), lineage=tip.lineage, dates=len(names), trading_enabled=False)
    if forensic:
        result["forensic"] = extras
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--epoch", type=Path, required=True)
    parser.add_argument("--lineage", required=True)
    parser.add_argument("--due", type=date.fromisoformat, required=True)
    parser.add_argument("--forensic", action="store_true", help="Inspect only the last accepted prefix, held")
    args = parser.parse_args()
    os.umask(0o077)
    require(sys.flags.isolated and sys.flags.dont_write_bytecode and os.getuid() == os.geteuid() == 1002)
    require(not any(k.startswith(("PG", "APCA_", "ALPACA_", "STOCKER_")) for k in os.environ))
    seed, actions = source.build(args.epoch, daily.SNAPSHOT, daily.BASE / "cold-inputs-v7")
    target = daily.BASE / (("forensic-" if args.forensic else "detached-") + str(args.due))
    with daily._reader() as db:
        db.read_only = True
        print(json.dumps(recover(db, target, seed, actions, args.due, args.lineage,
                                 daily.RECOVERY, daily.WORK, forensic=args.forensic), sort_keys=True))


if __name__ == "__main__":
    main()
