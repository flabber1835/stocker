"""Private offline research evidence. No broker, network or strategy execution."""

import argparse
from contextlib import closing, contextmanager
from datetime import date
import gzip
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import sqlite3
import tempfile
from typing import BinaryIO, Callable
from zipfile import ZipFile


_CHUNK = 1 << 20
_LAYOUT = """
CREATE TABLE objects(sha TEXT PRIMARY KEY, size INTEGER NOT NULL) STRICT;
CREATE TABLE chunks(
    sha TEXT REFERENCES objects, seq INTEGER, data BLOB NOT NULL, PRIMARY KEY(sha, seq)
) STRICT, WITHOUT ROWID;
CREATE TABLE assets(name TEXT PRIMARY KEY, sha TEXT NOT NULL REFERENCES objects) STRICT;
CREATE TABLE sessions(day TEXT PRIMARY KEY, provenance TEXT NOT NULL, outcome TEXT NOT NULL) STRICT;
"""


def _json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _pin(db: sqlite3.Connection) -> str:
    digest = sha256(b"testudo-offline-history/1\n")
    for query in ("SELECT sha,size FROM objects ORDER BY sha",
                  "SELECT name,sha FROM assets ORDER BY name",
                  "SELECT day,provenance,outcome FROM sessions ORDER BY day"):
        digest.update(query.encode() + b"\n")
        for row in db.execute(query):
            digest.update(_json(row).encode() + b"\n")
    return digest.hexdigest()


def _name(name: str) -> str:
    path = PurePosixPath(name)
    if (not path.parts or path.is_absolute() or ".." in path.parts or str(path) != name
            or "\\" in name or "\x00" in name or ":" in name):
        raise ValueError("Invalid relative asset name")
    return name


def _store(db, name: str, stream: BinaryIO, expected: str, size: int) -> None:
    new = db.execute("INSERT INTO objects VALUES (?,?) ON CONFLICT(sha) DO NOTHING",
                     (expected, size)).rowcount
    digest = sha256()
    total = sequence = 0
    while block := stream.read(_CHUNK):
        total += len(block)
        if total > size:
            raise ValueError("Unexpected asset size")
        digest.update(block)
        if new:
            db.execute("INSERT INTO chunks VALUES (?,?,?)", (expected, sequence, block))
        sequence += 1
    if total != size or digest.hexdigest() != expected:
        raise ValueError(f"Input digest or length mismatch for {name}")
    if not new:
        _check(db, expected, size)
    db.execute("INSERT INTO assets VALUES (?,?)", (_name(name), expected))


def _check(db, expected: str, size: int, destination: BytesIO | None = None) -> None:
    digest = sha256()
    total = 0
    rows = db.execute("SELECT seq,data FROM chunks WHERE sha=? ORDER BY seq", (expected,))
    for index, (seq, block) in enumerate(rows):
        total += len(block)
        if index != seq or not block or len(block) > _CHUNK or total > size:
            raise ValueError("Invalid object chunks")
        digest.update(block)
        if destination is not None:
            destination.write(block)
    if total != size or digest.hexdigest() != expected:
        raise ValueError("Stored object digest or length mismatch")


def _private(path: Path) -> Path:
    path = path.absolute()
    if path.resolve() != path or path.parent.stat().st_mode & 0o077:
        raise ValueError("Use a private directory without links")
    return path


@contextmanager
def _transaction(path: Path, *, pin: str, write: bool = False, initialize: bool = False):
    uri = _private(path).as_uri() + ("?mode=rw" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if not initialize and pin != _pin(db):
            raise ValueError("History pin mismatch")
        yield db
        db.commit()


class _Reader:
    def __init__(self, db: sqlite3.Connection):
        self._db = db

    def read(self, name: str) -> bytes:
        ref = self._db.execute(
            "SELECT sha,size FROM assets JOIN objects USING(sha) WHERE name=?", (name,)
        ).fetchone()
        if not ref:
            raise KeyError(name)
        data = BytesIO()
        _check(self._db, *ref, data)
        return data.getvalue()

    def session(self, day: str) -> dict:
        row = self._db.execute(
            "SELECT provenance,outcome FROM sessions WHERE day=?", (day,)
        ).fetchone()
        if not row:
            raise KeyError(day)
        return dict(day=day, provenance=row[0], outcome=json.loads(row[1]))


@contextmanager
def History(database: Path, root_sha256: str):
    """Read a pinned snapshot without opening the original evidence files."""
    with _transaction(database, pin=root_sha256) as db:
        yield _Reader(db)


def verify(database: Path, root_sha256: str) -> None:
    """Check every byte independently of the original archives."""
    with _transaction(database, pin=root_sha256) as db:
        if (db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or db.execute("PRAGMA foreign_key_check").fetchone()
                or db.execute("SELECT sha FROM objects EXCEPT SELECT sha FROM assets").fetchone()):
            raise ValueError("Invalid history database")
        for sha, size in db.execute("SELECT sha,size FROM objects"):
            _check(db, sha, size)


def _publish(database: Path, populate: Callable[[sqlite3.Connection], None]) -> str:
    path = _private(database)
    if path.exists():
        raise FileExistsError(path)
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        stage = Path(directory) / "history.sqlite"
        stage.touch(mode=0o600, exist_ok=False)
        with _transaction(stage, write=True, pin="", initialize=True) as db:
            for statement in _LAYOUT.strip().strip(";").split(";"):
                db.execute(statement)
            populate(db)
            pin = _pin(db)
        verify(stage, pin)
        os.link(stage, path)
    return pin


def append_day(database: Path, root_sha256: str, session: str, outcome: dict,
               assets: dict[str, bytes], provenance: str) -> str:
    """Append a supplied research day only. Caller checks calendar and evidence quality."""
    if (date.fromisoformat(session).isoformat() != session or not isinstance(outcome, dict)
            or not outcome or not assets or provenance not in {"native", "reconstructed"}):
        raise ValueError("Invalid research day")
    with _transaction(database, write=True, pin=root_sha256) as db:
        if session <= db.execute("SELECT max(day) FROM sessions").fetchone()[0]:
            raise ValueError("Session is not newer")
        for name, value in assets.items():
            if not isinstance(value, bytes) or not value:
                raise ValueError("Missing daily evidence")
            _store(db, f"daily/{session}/{_name(name)}", BytesIO(value),
                   sha256(value).hexdigest(), len(value))
        db.execute("INSERT INTO sessions VALUES (?,?,?)", (session, provenance, _json(outcome)))
        return _pin(db)


_BASE = "baselines/testudo-2016-expanded-20261224"
_RECEIPT = "89c32e17d0ad3f9599a523e2f20625ad25e6e106580d1fa6b7365fdd55d95b0d"
ADOPTED = "777bee0980d9e9f50921ea3eb3da725a8718e1047334b41b7c555d6676a829d5"


def _inputs() -> set[str]:
    # This allowlist includes the complete observation history, even where
    # the reference used derived ranking arrays instead of raw prices.
    private = "stocker-private-inputs/"
    early = private + "dell-replay/pit-prefix-evidence/canonical-2005/"
    annual = private + "pit-v2/"
    formation = "stocker-v3-formation-20261214/private/"
    names = {
        early + "observations-2005.csv.gz",
        private + "dell-replay/owned55-stage2-repair-20260929-v2/supplements.json",
        formation + "ids.json", formation + "actions.json",
        "stocker-sentinel-v3-20261213/cash-terms.csv",
        "stocker-overlap-20261214/terms.tsv",
        "stocker-paired-replay-20261214/private/mergers-2022.json",
        "stocker-paired-replay-20261214/private/mant.json",
        "stocker-alpaca-qualification-20261214/private/actions-2026.gz",
        "rc1-sip-run/private-today.json",
        "stocker-input-recovery-20261212/historical-reader/research/economic_replay60/classification-intervals.json.gz",
    }
    for label in ("lead", "measurements", "issuer-exclusions"):
        names.add(f"stocker-rc1-20261214/{label}.csv")
    for label in ("benchmark", "cash", "metadata-timeline", "terminal-events", "actions"):
        names.update(prefix + label + ".csv.gz" for prefix in (early, annual))
    for year in range(2006, 2027):
        names.update((annual + f"observations-{year}.csv.gz",
                      f"stocker-core-path-20261213/private/{year}.npy",
                      formation + f"index{year}.npy", formation + f"window{year}.npz",
                      formation + f"order{year}.json"))
    return {"scratch/" + name for name in names}


def _source(folder: Path, name: str) -> Path:
    path = folder / _name(name)
    if path.resolve() != path or not path.is_file():
        raise ValueError("Expected a regular research input")
    return path


def _metadata(folder: Path, name: str, expected: str):
    # Only small, independently pinned descriptors are interpreted.
    with _source(folder, name).open("rb") as stream:
        content = stream.read(16 << 20)
    if sha256(content).hexdigest() != expected or len(content) == 16 << 20:
        raise ValueError(f"Invalid descriptor {name}")
    return json.loads(gzip.decompress(content) if name.endswith(".gz") else content)


def _archive(db, folder: Path, expected: str) -> None:
    key = "manifest.json.gz"
    manifest = _metadata(folder, key, expected)
    _file(db, folder, key, expected)
    needed = _inputs()
    for part in manifest["parts"]:
        members = [(name, size, pin) for name, size, pin in part["members"] if name in needed]
        if members:
            with ZipFile(_source(folder, part["file"])) as source:
                for name, size, pin in members:
                    with source.open(name) as stream:
                        _store(db, name, stream, pin, size)
                    needed.remove(name)
    if needed:
        raise ValueError("Archive is missing required inputs")


def _file(db, root: Path, name: str, digest: str) -> None:
    with _source(root, name).open("rb") as stream:
        _store(db, name, stream, digest, os.fstat(stream.fileno()).st_size)


def _research(root: Path, receipt: dict) -> dict[str, str]:
    evidence = "evidence-2016-v2/"
    assets = {f"{_BASE}/receipt.json": _RECEIPT, **receipt["sources_sha256"]}
    assets.update({f"{_BASE}/{k}": v for k, v in receipt["files_sha256"].items()})
    # The retained instrumentation pins these inputs separately from the receipt.
    nested = {
        "observed-later-bars.json": "2351a048c04952229e0f24c6396e7b81d7927e58c7108dfb05e1ce57243512e6",
        "retrospective/market-index.json.gz": "993c5c2b0637cd3e1213ad0561382832a1f13f594516e920a2f60072df9f41a4",
        "retrospective/declared.json.gz": "e60da76744af26b13cdc658219ee94eaffc85d2bc23661baeb622974a7129f84",
        "retrospective/bridge-history.json": "5f5749203f24d1737dabd1330dd662ea70b5003ae855675878a113f53974fc5e",
        "retrospective/late-successors.json": "35603c7743b098c6e122e86edce53cdc057601e692b475aa316d3b9cbcb83a5e",
        "classification-overlay/market-index.json.gz": "149c8d3079a78ad4bb37f08512dc6c42eed8e282fd0baa6a4de85ef4d49cf5dc",
        "evidence-nasdaq/as-of.json": "c4f849993df7af08f55ace7d5223b53e454284163d91c14abab3da0c2a76e8e5",
        "wayback/receipts.json": "10a0919a7faebb0110822e92e0d81506fef26533b7d59d3e6ddd36d9e33fee25",
        "materiality-20261224/admission-screen/screen.json": "7078b73c93863289586dc1bfa49262558b7acbbf137c0b9fd8a18c55248e6a35",
        "retrospective-listing-review/checks.json": "a2fa3d52efae2d8aa972a9a5059f5be029bda42f695e1ce383487f56c2eb6dce",
    }
    assets.update({evidence + k: v for k, v in nested.items()})
    for key in ("retrospective/market-index.json.gz", "classification-overlay/market-index.json.gz",
                "retrospective-listing-review/checks.json", "evidence-nasdaq/as-of.json",
                "wayback/receipts.json", "reconstruction-corrected/receipt.json"):
        index = _metadata(root, evidence + key, assets[evidence + key])
        if key.endswith("as-of.json"):
            index = {row[2] + ".txt.gz": row[6] for row in index}
        elif key.endswith("receipts.json"):
            index = {row[0] + ".json": row[3] for row in index}
        elif key.endswith("receipt.json"):
            index = index["files"]
        directory = evidence + key.split("/")[0] + "/"
        assets.update({directory + _name(k): v for k, v in index.items()})
    return assets


def _sessions(db, series: dict, receipt: dict) -> None:
    through = receipt["history"]["archive_eligibility_through"]
    for row, cash, lots, usd in zip(series["session_rows"], series["book_cash"],
                                    series["lots"], series["usd"], strict=True):
        day = row[0]
        if day != cash[0]:
            raise ValueError("Session cash mismatch")
        kind = "archive_eligibility" if day <= through else "reconstructed"
        result = dict(session_row=row, book_cash=cash[1], lots=lots, usd=usd,
                      activity=series["activity"].get(day), measurements=series["measurements"].get(day))
        db.execute("INSERT INTO sessions VALUES (?,?,?)", (day, kind, _json(result)))


def build(database: Path, archive: Path, research: Path) -> str:
    archive, research = archive.resolve(strict=True), research.resolve(strict=True)
    receipt = _metadata(research, _BASE + "/receipt.json", _RECEIPT)
    files = _research(research, receipt)

    def populate(db):
        for name, digest in files.items():
            _file(db, research, name, digest)
        _sessions(db, json.loads(_Reader(db).read(_BASE + "/series.json")), receipt)
        _archive(db, archive, receipt["history"]["archive_manifest_sha256"])
        if _pin(db) != ADOPTED:
            raise ValueError("Wrong input inventory or adopted session history")

    return _publish(database, populate)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("build")
    for label in ("database", "archive", "research"):
        create.add_argument(label, type=Path)
    check = commands.add_parser("verify")
    check.add_argument("database", type=Path)
    check.add_argument("sha256")
    args = parser.parse_args()
    if args.command == "build":
        print(build(args.database, args.archive, args.research))
    else:
        verify(args.database, args.sha256)
        print("History verified.")
