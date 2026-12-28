"""Recover and verify a daily chain away from the active account, with no order operations."""

import argparse
from datetime import date
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deploy import aegis_cold_journal as cold, aegis_cold_seed as source, aegis_daily as daily
from stocker_batch import aegis_journal as ledger
from stocker_batch.aegis_books import require


def recover(db, root, seed, actions, due, expected, archive, original):
    """Accept only a complete native replay with the separately supplied lineage."""
    cold._directory(root.parent)
    cold._directory(archive)
    require(not os.path.lexists(root) and root.resolve() == root and root != daily.WORK
            and not any(root.is_relative_to(p) for p in (archive, original))
            and due > daily.FIRST and re.fullmatch("[a-f0-9]{64}", expected))
    with TemporaryDirectory(dir=root.parent) as name:
        work = Path(name) / "detached"
        tip, _ = cold.build(work, db, daily.SNAPSHOT, seed, actions, archive / "context", due)
        require(tip.lineage == expected)
        for folder in ("history", "context"):
            restored = work / folder
            retained = archive / folder
            cold._directory(retained)
            names = {p.name for p in restored.iterdir()}
            require(names == {p.name for p in retained.iterdir()})
            for file in names:
                require(ledger.read(restored / file) == ledger.read(retained / file))
            if os.path.lexists(original / folder):
                cold._directory(original / folder)
                for p in (original / folder).glob("*.json"):
                    require(p.name in names and ledger.read(p) == ledger.read(restored / p.name))
        require(not os.path.lexists(root))
        work.rename(root)
    return dict(session=str(due), lineage=tip.lineage, dates=len(names), trading_enabled=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--epoch", type=Path, required=True)
    parser.add_argument("--lineage", required=True)
    parser.add_argument("--due", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    require(sys.flags.isolated and sys.flags.dont_write_bytecode and os.getuid() == os.geteuid() == 1002)
    require(not any(k.startswith(("PG", "APCA_", "ALPACA_", "STOCKER_")) for k in os.environ))
    seed, actions = source.build(args.epoch, daily.SNAPSHOT, daily.BASE / "cold-inputs-v7")
    target = daily.BASE / ("detached-" + str(args.due))
    with daily._reader() as db:
        db.read_only = True
        print(json.dumps(recover(db, target, seed, actions, args.due, args.lineage,
                                 daily.RECOVERY, daily.WORK), sort_keys=True))


if __name__ == "__main__":
    main()
