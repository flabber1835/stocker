"""Private offline research evidence. No broker, network or strategy execution."""

from contextlib import closing, contextmanager
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import sqlite3
import tempfile
from typing import BinaryIO, Callable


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
