"""Retain independent native observations before attempting any Testudo close."""

from datetime import date
from pathlib import Path

from . import rc1_daily, testudo_evidence as evidence
from .planning import PlanningRefused


def _installed(db):
    return db.execute("SELECT to_regnamespace('testudo_evidence') IS NOT NULL").fetchone()[0]


def sessions(db):
    return evidence.sessions(db) if _installed(db) else {}


def lookup(db, day: date) -> evidence.Record | None:
    """Only a genuinely absent observation permits the pre-database path."""
    if not _installed(db):
        return None
    row = db.execute("SELECT digest FROM testudo_evidence.days WHERE session = %s", (day,)).fetchone()
    return evidence.read(db, day, expected=row[0]) if row else None


def _pending(captures, due, retained):
    folder = captures / "daily"
    if folder.is_symlink():
        raise ValueError("invalid daily directory")
    try:
        names = sorted(folder.iterdir(), reverse=True)
    except FileNotFoundError:
        return
    for path in names:
        if path.suffix != ".json":
            continue
        try:
            day = date.fromisoformat(path.stem)
        except ValueError:
            continue
        if path.stem == str(day) and day <= due and day not in retained:
            yield day


def sync(db, source, captures: Path, *, due: date, receipt) -> dict[date, str]:
    """Each observation commits independently. A bad day must not starve the others."""
    evidence.initialize(db)
    retained = evidence.sessions(db)
    failed = False
    for day in _pending(captures, due, retained):
        try:
            pin = receipt(captures, day)
            raw = rc1_daily._receipt_bytes(captures, day)
            if rc1_daily.Receipt.model_validate_json(raw).version != "rc1-daily-1":
                continue
            evidence.append(db, source(), captures, day, receipt_sha256=pin)
            retained[day] = pin
        except (ValueError, OSError, EOFError):  # PlanningRefused is a ValueError.
            failed = True
    if failed:
        raise PlanningRefused("TESTUDO_EVIDENCE_CONFLICT", "Verify incomplete Testudo market observations")
    return retained
