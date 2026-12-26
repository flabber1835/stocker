"""Index exact-session prices without making another copy of the private price archive."""

import csv
import gzip
import hashlib
import io
import sqlite3
import zipfile
from contextlib import contextmanager
from pathlib import Path

from . import archive

_HEADER = (
    "session,security_id,ticker,issuer_id,issuer_source,security_type,security_type_source,"
    "security_type_eligible,sic,ff12,sector_source,listing_active,listing_first_session,"
    "exchange,exchange_authoritative,raw_open,raw_close,signal_close,reported_volume,"
    "raw_compatible_volume,split_ratio,dividend_per_share,tradeable,metadata_admitted,identity_source"
)


@contextmanager
def _verified(root: Path, name: str, member: tuple[str, int, str]):
    filename, size, digest = member
    path = root / filename
    if path.resolve().parent != root.resolve():
        raise ValueError("price archive outside root")
    # Hold one compressed member. Stream both the outer ZIP and decompressed CSV.
    with io.BytesIO() as data:
        with zipfile.ZipFile(path) as part:
            if part.getinfo(name).file_size != size:
                raise ValueError("price member size mismatch")
            with part.open(name) as src:
                while block := src.read(1024 * 1024):
                    data.write(block)
        if data.tell() != size or hashlib.sha256(data.getbuffer()).hexdigest() != digest:
            raise ValueError(f"price member digest mismatch: {name}")
        data.seek(0)
        with gzip.GzipFile(fileobj=data, mode="rb") as stream:
            if stream.readline().rstrip(b"\r\n") != _HEADER.encode():
                raise ValueError("unexpected price columns")
            yield stream


def _sessions(stream, name: str):
    """Offsets count uncompressed bytes. Each row starts with an unquoted ISO day."""
    start = offset = stream.tell()
    prefix = None
    rows = 0
    for line in stream:
        if line[:11] != prefix:
            if line[10:11] != b",":
                raise ValueError("invalid price row prefix")
            if rows:
                yield day, name, rows, start, offset - start
            prefix = line[:11]
            day = archive._day(prefix[:10].decode("ascii"))
            start, rows = offset, 0
        rows += 1
        offset += len(line)
    if rows:
        yield day, name, rows, start, offset - start


def _index(db: sqlite3.Connection, root: Path, manifest_sha: str) -> dict:
    if not db.execute("SELECT 1 FROM source WHERE name='manifest.json.gz' AND sha256=?",
                      (manifest_sha,)).fetchone():
        raise ValueError("price manifest differs from archive")
    return archive._index(root, manifest_sha)


def load(db: sqlite3.Connection, root: Path, manifest_sha: str, first_year: int) -> None:
    """Verify full annual members and require exact agreement with the benchmark calendar."""
    index = _index(db, root, manifest_sha)
    db.execute("""CREATE TABLE price_session (
        day TEXT PRIMARY KEY REFERENCES archive_session(day),
        source_name TEXT NOT NULL REFERENCES source(name),
        rows INTEGER NOT NULL CHECK(rows>0),
        offset_bytes INTEGER NOT NULL, length_bytes INTEGER NOT NULL)""")
    last = db.execute("SELECT max(day) FROM archive_session").fetchone()[0]
    if not last or first_year > int(last[:4]):
        raise ValueError("no benchmark price sessions")
    for year in range(first_year, int(last[:4]) + 1):
        name = f"{archive._PIT}observations-{year}.csv.gz"
        expected = [d for d, in db.execute(
            "SELECT day FROM archive_session WHERE day LIKE ? ORDER BY day", (f"{year}-%",)
        )]
        with _verified(root, name, index[name]) as stream:
            sessions = list(_sessions(stream, name))
        if not expected or [s[0] for s in sessions] != expected:
            raise ValueError(f"price sessions differ from benchmark in {year}")
        db.execute("INSERT INTO source VALUES (?,?)", (name, index[name][2]))
        db.executemany("INSERT INTO price_session VALUES (?,?,?,?,?)", sessions)


def lookup(db: sqlite3.Connection, root: Path, manifest_sha: str, day: str) -> list[dict[str, str]]:
    """Return original exact-day fields only after rechecking the source and locator."""
    locator = db.execute("""SELECT source_name, sha256, rows, offset_bytes, length_bytes
        FROM price_session JOIN source ON source.name=source_name WHERE day=?""", (day,)).fetchone()
    if locator is None:
        raise KeyError(day)
    name, digest, count, offset, length = locator
    member = _index(db, root, manifest_sha)[name]
    if name != f"{archive._PIT}observations-{day[:4]}.csv.gz" or digest != member[2]:
        raise ValueError("unverified price locator")
    with _verified(root, name, member) as stream:
        stream.seek(offset)
        content = stream.read(length)
        if not content.endswith(b"\n") and stream.read(1):
            raise ValueError("truncated price lookup")
    reader = csv.DictReader(io.StringIO(content.decode("utf-8")), _HEADER.split(","), strict=True)
    rows = list(reader)
    if len(content) != length or len(rows) != count or any(
        row["session"] != day or None in row or None in row.values() for row in rows
    ):
        raise ValueError("price lookup disagrees with session index")
    return rows
