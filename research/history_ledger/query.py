"""Look up as-of evidence in one verified read-only generation."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from .build import _digest
from .evidence import lookup


def query(generation: Path, day: str, ticker: str, security_id: str | None = None):
    receipt = json.loads((generation / "receipt.json").read_bytes())
    path = (generation / "sources.sqlite").resolve(strict=True)
    if receipt["eligible_for_trading"] is not False or _digest(path) != receipt["sha256"]["sources.sqlite"]:
        raise ValueError("Unexpected source generation")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        return lookup(db, day, ticker, security_id)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("generation", type=Path)
    parser.add_argument("day")
    parser.add_argument("ticker")
    parser.add_argument("--security-id")
    print(json.dumps(query(**vars(parser.parse_args())), indent=2))
