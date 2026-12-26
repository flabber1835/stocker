"""Import pinned research inputs. Preserve claims separately from later corrections."""

import csv
import gzip
import hashlib
import io
import json
import re
import sqlite3
import zipfile
from datetime import date
from pathlib import Path

_PIT = "scratch/stocker-private-inputs/pit-v2/"
_REVIEW = "scratch/stocker-corrections-20261214/"
_INTERVALS = (
    "scratch/stocker-input-recovery-20261212/historical-reader/research/"
    "economic_replay60/classification-intervals.json.gz"
)

# Only local constants define column names. Store decimal and identifier strings verbatim.
_FILES = {
    "archive_session": (_PIT + "benchmark.csv.gz", "session ticker close_to_close_factor level",
                        "PRIMARY KEY(day)"),
    "archive_metadata": (
        _PIT + "metadata-timeline.csv.gz",
        "effective_session security_id ticker issuer_id issuer_source security_type "
        "security_type_source security_type_eligible sic ff12 sector_source "
        "listing_first_session metadata_admitted",
        "PRIMARY KEY(security_id,effective_session), CHECK(listing_first_session<=effective_session), "
        "CHECK(security_type IN ('common','non_common','unknown') AND "
        "security_type_eligible=metadata_admitted AND "
        "metadata_admitted=CASE WHEN security_type='common' THEN '1' ELSE '0' END)",
    ),
    "archive_action": (
        _PIT + "actions.csv.gz",
        "effective_session security_id ticker action vendor_value canonical_value disposition "
        "sep_derived_value known_by authority evidence_hash",
        "source_row INTEGER PRIMARY KEY, CHECK(known_by<=effective_session)",
    ),
    "archive_terminal": (
        _PIT + "terminal-events.csv.gz",
        "effective_session security_id ticker kind disposition cash_per_share delivered_security_id "
        "delivered_ticker delivered_issuer_id exchange_ratio cash_in_lieu_price_per_delivered_share "
        "reference authority evidence_hash",
        "PRIMARY KEY(security_id,effective_session)",
    ),
    "archive_reference": (_REVIEW + "sources.csv", "key evidence link sha256",
                          "PRIMARY KEY(key), CHECK(length(sha256)=64 AND sha256 NOT GLOB '*[^a-f0-9]*')"),
    "archive_repair": (
        _REVIEW + "identity-repairs.csv", "label filing_entity period_start period_end reference",
        "PRIMARY KEY(label,period_start), CHECK(period_start<=period_end), "
        "FOREIGN KEY(reference) REFERENCES archive_reference(key)",
    ),
}
_OPTIONAL = frozenset(
    "sic vendor_value canonical_value sep_derived_value evidence_hash cash_per_share "
    "delivered_security_id delivered_ticker delivered_issuer_id exchange_ratio "
    "cash_in_lieu_price_per_delivered_share".split()
)
_DATES = {"session", "effective_session", "known_by", "listing_first_session", "period_start", "period_end"}


def _day(value: str) -> str:
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError("expected ISO calendar date")
    return value


def _rows(content: bytes, fields: list[str]):
    rows = csv.reader(io.TextIOWrapper(io.BytesIO(content), encoding="utf-8", newline=""), strict=True)
    if next(rows, None) != fields:
        raise ValueError("archive columns changed")
    dates = [i for i, name in enumerate(fields) if name in _DATES]
    for row in rows:
        if len(row) != len(fields):
            raise ValueError("wrong archive row width")
        for i in dates:
            _day(row[i])
        yield [v or None for v in row]


def _index(root: Path, manifest_sha: str) -> dict:
    raw = (root / "manifest.json.gz").read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest_sha:
        raise ValueError("archive manifest digest mismatch")
    manifest = json.loads(gzip.decompress(raw))
    index = {}
    for part in manifest["parts"]:
        filename = part["file"]
        if not re.fullmatch(r"Stocker-[0-9]+\.zip", filename):
            raise ValueError("unexpected ZIP name")
        for name, size, digest in part["members"]:
            if name in index:
                raise ValueError("duplicate manifest member")
            index[name] = (filename, size, digest)
    if len(index) != manifest["count"]:
        raise ValueError("manifest count mismatch")
    return index


def _classes(db: sqlite3.Connection, content: bytes) -> None:
    data = json.loads(content)
    if data["schema"] != "economic-classification-intervals/1" or not data["intervals"]:
        raise ValueError("unexpected classification format")
    if len({r["security_id"] for r in data["intervals"]}) != data["security_count"]:
        raise ValueError("classification count mismatch")
    db.execute("""CREATE TABLE archive_class (
        security_id TEXT NOT NULL, ticker TEXT NOT NULL, first TEXT NOT NULL, last TEXT NOT NULL,
        classification TEXT NOT NULL CHECK(classification IN ('common','non_common')),
        PRIMARY KEY(security_id,first), CHECK(first<=last))""")
    db.executemany("INSERT INTO archive_class VALUES (?,?,?,?,?)", (
        (r["security_id"], r["ticker"], _day(r["first"]), _day(r["last"]), r["classification"])
        for r in data["intervals"]
    ))
    if db.execute("""SELECT 1 FROM archive_class c WHERE
            NOT EXISTS (SELECT 1 FROM archive_metadata m WHERE
                        m.security_id=c.security_id AND m.ticker=c.ticker)
            OR EXISTS (SELECT 1 FROM archive_class b WHERE b.security_id=c.security_id
                       AND b.first<c.first AND b.last>=c.first) LIMIT 1""").fetchone():
        raise ValueError("orphaned or overlapping classification interval")


def load(db: sqlite3.Connection, review: sqlite3.Connection, root: Path, manifest_sha: str) -> None:
    """Use the caller's transactions. Only read the seven pinned members, never unpack them."""
    if db is review:
        raise ValueError("separate retrospective database required")
    index = _index(root, manifest_sha)
    db.execute("INSERT INTO source VALUES (?,?)", ("manifest.json.gz", manifest_sha))

    def read(name: str) -> bytes:
        filename, size, digest = index[name]
        path = root / filename
        if path.resolve().parent != root.resolve():
            raise ValueError("archive outside root")
        with zipfile.ZipFile(path) as part:
            if part.getinfo(name).file_size != size:
                raise ValueError(f"archive member size mismatch: {name}")
            raw = part.read(name)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(f"archive member digest mismatch: {name}")
        db.execute("INSERT INTO source VALUES (?,?)", (name, digest))
        return gzip.decompress(raw) if name.endswith(".gz") else raw

    for table, (name, schema, constraints) in _FILES.items():
        dest = review if name.startswith(_REVIEW) else db
        fields = schema.split()
        columns = ",".join(
            ("day" if col == "session" else col) + (" TEXT" if col in _OPTIONAL else " TEXT NOT NULL")
            for col in fields
        )
        dest.execute(f"CREATE TABLE {table} ({columns},{constraints})")
        # Several events can share a date, security ID and action name. Preserve file order.
        insert = ",".join("?" for _ in fields) + (",NULL" if table == "archive_action" else "")
        dest.executemany(f"INSERT INTO {table} VALUES ({insert})", _rows(read(name), fields))
        if not dest.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            raise ValueError(f"empty archive table: {table}")
        if "effective_session" in fields and db.execute(
            f"SELECT 1 FROM {table} WHERE effective_session NOT IN (SELECT day FROM archive_session) LIMIT 1"
        ).fetchone():
            raise ValueError(f"off-calendar event: {table}")
    db.execute("CREATE INDEX action_dates ON archive_action(security_id,effective_session,known_by)")
    if review.execute("PRAGMA foreign_key_check(archive_repair)").fetchone():
        raise ValueError("missing correction reference")
    _classes(db, read(_INTERVALS))
