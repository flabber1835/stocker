"""Index SEC Form 3/4/5 observations from a pinned, local Git revision."""

import hashlib
import io
import os
import re
import sqlite3
import subprocess
import zipfile
from datetime import date
from pathlib import Path

from tools import sec_pit_reconstruct as sec


def _read(repository: Path, revision: str, name: str) -> bytes:
    root = str(repository.resolve(strict=True))
    # WSL can see a different owner on the Windows mount. Scope trust to
    # this invocation and the exact input repository. Forbid lazy downloads.
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-c", f"safe.directory={root}", "-C", root,
         "cat-file", "blob", f"{revision}:{name}"],
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
    )


def _import(db: sqlite3.Connection, name: str, raw: bytes, quarter: sec.Quarter) -> None:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        member = sec.find_submission_member(archive)
        text = sec.decode_submission(archive.read(member))
    db.execute("INSERT INTO source VALUES (?,?)", (name, hashlib.sha256(raw).hexdigest()))

    def records():
        for row in sec.parse_submission_text(text, archive=name, member=member):
            day = date.fromisoformat(row.filing_date)
            if (day.year, (day.month - 1) // 3 + 1) != (quarter.year, quarter.quarter):
                raise ValueError(f"filing outside quarter in {name} at row {row.row_number}")
            yield (row.filing_date, row.issuer_trading_symbol, str(int(row.issuer_cik)),
                   row.accession_number, row.issuer_name, row.document_type,
                   row.period_of_report, name, member, row.row_number)

    result = db.executemany("INSERT INTO insider VALUES (?,?,?,?,?,?,?,?,?,?)", records())
    if result.rowcount < 1:
        raise ValueError(f"no submissions in {name}")


def load(db: sqlite3.Connection, repository: Path, revision: str, start: str, end: str) -> None:
    """Import every quarterly submission table in [start, end] in the caller's transaction."""
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("expected full revision ID")
    quarter, through = sec.Quarter.parse(start), sec.Quarter.parse(end)
    if quarter > through:
        raise ValueError("reversed quarters")
    db.execute("""CREATE TABLE insider (
        filing_day TEXT NOT NULL, ticker TEXT NOT NULL, cik TEXT NOT NULL,
        accession TEXT NOT NULL PRIMARY KEY, issuer TEXT NOT NULL, form TEXT NOT NULL,
        period TEXT NOT NULL, source TEXT NOT NULL REFERENCES source(name),
        member TEXT NOT NULL, source_row INTEGER NOT NULL)""")
    while quarter <= through:
        name = f"sec-filings/{quarter.label().lower()}_form345.zip"
        _import(db, name, _read(repository, revision, name), quarter)
        quarter = quarter.next()
    db.execute("CREATE INDEX insider_ticker_day ON insider(ticker, filing_day)")


def prior(db: sqlite3.Connection, ticker: str, session: date) -> sqlite3.Cursor:
    """Look up all earlier issuer leads. A filing date alone cannot establish same-day availability."""
    symbol = sec.normalize_symbol(ticker)
    if not symbol or type(session) is not date:
        raise ValueError("expected symbol and session date")
    return db.execute("""SELECT filing_day, cik, accession FROM insider
                         WHERE ticker=? AND filing_day<? ORDER BY filing_day,accession""",
                      (symbol, session.isoformat()))
