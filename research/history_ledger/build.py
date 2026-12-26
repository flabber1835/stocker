"""Build a new private evidence generation offline. All input hashes are external pins."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from . import archive, directories, evidence, insiders, prices, review, submissions


@contextmanager
def _database(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA cache_size=-32768")
        db.execute("BEGIN")
        db.execute("CREATE TABLE source(name TEXT PRIMARY KEY, sha256 TEXT NOT NULL)")
        yield db
        if db.execute("PRAGMA foreign_key_check").fetchone() or db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Invalid database")
        db.commit()


def _counts(db):
    return {name: db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
            for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(*, output, archive_root, repository, study_root, cache, calendar, pins):
    if output.exists():
        raise FileExistsError(output)
    raw = calendar.read_bytes()
    if hashlib.sha256(raw).hexdigest() != pins["calendar"]:
        raise ValueError("Exchange calendar changed")
    closes = json.loads(raw)
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".staging-") as tmp:
        stage = Path(tmp)
        with _database(stage / "sources.sqlite") as db, _database(stage / "reconstruction.sqlite") as sim:
            db.execute("INSERT INTO source VALUES ('calendar.json',?)", (pins["calendar"],))
            archive.load(db, sim, archive_root, pins["manifest"])
            prices.load(db, archive_root, pins["manifest"], int(min(closes)[:4]) - 1)
            print("Indexed archived sessions and prices", flush=True)
            directories.load(db, study_root, pins["nasdaq"], pins["wayback"])
            evidence.sessions(db, closes)
            submissions.load(db, cache, pins["submissions"], pages_digest=pins.get("pages"))
            print("Checked market closes and SEC receipts", flush=True)
            review.load(sim, study_root, pins, sorted(closes))
            report = evidence.audit(db, sim)
            print("Compared simulation paths", flush=True)
            insiders.load(db, repository, pins["revision"], pins["first_quarter"], pins["last_quarter"])
            report.update(observations=_counts(db), reconstruction=_counts(sim),
                          price_rows=db.execute("SELECT sum(rows) FROM price_session").fetchone()[0],
                          start=min(closes), end=max(closes), pins=pins, eligible_for_trading=False)
        report["sha256"] = {p.name: _digest(p) for p in stage.glob("*.sqlite")}
        (stage / "receipt.json").write_text(json.dumps(report, sort_keys=True, indent=2) + "\n")
        stage.rename(output)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ["archive-root", "repository", "study-root", "cache", "calendar", "pins", "output"]:
        parser.add_argument("--" + option, type=Path, required=True)
    args = vars(parser.parse_args())
    args["pins"] = json.loads(args["pins"].read_bytes())
    os.umask(0o077)
    print(json.dumps(build(**args), sort_keys=True))
