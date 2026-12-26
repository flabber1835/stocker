"""Index pinned exchange and SEC captures without inferring eligibility."""
import gzip
import hashlib
import json
import re
import sqlite3
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


_NY = ZoneInfo("America/New_York")
_HEADER = ("Nasdaq Traded|Symbol|Security Name|Listing Exchange|Market Category|ETF|"
           "Round Lot Size|Test Issue|Financial Status|CQS Symbol|NASDAQ Symbol|NextShares")


def _read(db, root, name, digest):
    raw = (root / name).read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f"Digest mismatch for {name}")
    db.execute("INSERT INTO source(name,sha256) VALUES (?,?)", (name, digest))
    return raw


def _utc(stamp):
    value = datetime.fromisoformat(stamp)
    if value.tzinfo is None:
        raise ValueError("Expected time zone")
    return value.astimezone(UTC)


def _listings(raw, snapshot, created):
    head, *rows, trailer = gzip.decompress(raw).decode().splitlines()
    if head != _HEADER or not rows or trailer != created.strftime("File Creation Time: %m%d%Y%H:%M|||||"):
        raise ValueError("Directory header, body or creation time mismatch")
    for row in rows:
        fields = row.split("|")
        if len(fields) != 12 or not fields[1] or any(fields[i] not in ("Y", "N") for i in (0, 5, 7)):
            raise ValueError("Malformed exchange record")
        yield snapshot, fields[1], fields[2], fields[3], fields[0], fields[5], fields[7], fields[8]


def _nasdaq(db, root, digest):
    records = json.loads(_read(db, root, "evidence-nasdaq/as-of.json", digest))
    if not records:
        raise ValueError("Missing trading sessions")
    seen = {}
    previous = None
    for day, end, key, stamp, publication, revision, sha, fresh in records:
        close, published = _utc(end), _utc(publication)
        if close.astimezone(_NY).date().isoformat() != day or (previous and close <= previous):
            raise ValueError("Invalid session sequence")
        wall = datetime.fromisoformat(stamp)
        if wall.tzinfo or date.fromisoformat(key).isoformat() != key or not re.fullmatch("[a-f0-9]{40}", revision):
            raise ValueError("Invalid snapshot receipt")
        local = wall.replace(tzinfo=_NY)
        created = local.astimezone(UTC)
        if local.utcoffset() != local.replace(fold=1).utcoffset() or not created <= published <= close:
            raise ValueError("Ambiguous or unavailable directory at close")
        if previous is None:
            # Conservative initial boundary if the prior week's last weekday was a holiday.
            prior = date.fromisoformat(day) - timedelta(days=1)
            while prior.weekday() >= 5:
                prior -= timedelta(days=1)
            previous = datetime.combine(prior, time(16), _NY).astimezone(UTC)
        if fresh is not (created > previous and key not in seen):
            raise ValueError("Inconsistent freshness flag")
        identity = (created.isoformat(), published.isoformat(), revision, sha)
        if key not in seen:
            name = f"evidence-nasdaq/{key}.txt.gz"
            raw = _read(db, root, name, sha)
            db.execute("INSERT INTO directory_snapshot VALUES (?,?,?,?,?)", (key, *identity[:3], name))
            db.executemany("INSERT INTO listing VALUES (?,?,?,?,?,?,?,?)", _listings(raw, key, local))
            seen[key] = identity
        elif seen[key] != identity:
            raise ValueError("Conflicting receipts for one snapshot")
        db.execute("INSERT INTO directory_session VALUES (?,?,?,?)", (day, close.isoformat(), key, fresh))
        previous = close


def _sec(db, root, digest):
    records = json.loads(_read(db, root, "wayback/receipts.json", digest))
    for stamp, url, _, sha, _ in records:
        if not re.fullmatch("[0-9]{14}", stamp) or url != (
            f"https://web.archive.org/web/{stamp}id_/https://www.sec.gov/files/company_tickers_exchange.json"
        ):
            raise ValueError("Invalid SEC archive receipt")
        captured = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=UTC).isoformat()
        name = f"wayback/{stamp}.json"
        rows = json.loads(_read(db, root, name, sha))
        if rows["fields"] != ["cik", "name", "ticker", "exchange"] or not rows["data"]:
            raise ValueError("Invalid SEC directory")
        db.execute("INSERT INTO sec_capture VALUES (?,?,?)", (captured, url, name))
        db.executemany("INSERT INTO sec_identity VALUES (?,?,?,?,?)", (
            (captured, ticker, str(cik), company, venue) for cik, company, ticker, venue in rows["data"]
        ))


def load(db: sqlite3.Connection, root: Path, nasdaq_sha: str, wayback_sha: str) -> None:
    """Use the caller's transaction. Dates of the two directories are independent."""
    db.execute("""CREATE TABLE directory_snapshot(
        snapshot TEXT PRIMARY KEY, created_utc TEXT, published_utc TEXT,
        revision TEXT, source_name TEXT REFERENCES source(name))""")
    db.execute("""CREATE TABLE directory_session(
        day TEXT PRIMARY KEY, close_utc TEXT, snapshot TEXT REFERENCES directory_snapshot,
        fresh INTEGER CHECK(fresh IN (0,1)))""")
    db.execute("""CREATE TABLE listing(
        snapshot TEXT REFERENCES directory_snapshot, ticker TEXT, name TEXT, venue TEXT,
        traded TEXT, etf TEXT, test TEXT, status TEXT, PRIMARY KEY(snapshot,ticker)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE sec_capture(
        captured_utc TEXT PRIMARY KEY, url TEXT, source_name TEXT REFERENCES source(name))""")
    db.execute("""CREATE TABLE sec_identity(
        captured_utc TEXT REFERENCES sec_capture, ticker TEXT, cik TEXT, name TEXT, venue TEXT,
        PRIMARY KEY(captured_utc,ticker,cik)) WITHOUT ROWID""")
    _nasdaq(db, root, nasdaq_sha)
    _sec(db, root, wayback_sha)
