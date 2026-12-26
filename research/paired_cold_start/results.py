"""Private, offline decision traces. Only aggregate results may leave the research folder."""

from contextlib import closing
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from pydantic import BaseModel, ConfigDict


FIRST_DECISION = "2026-10-16"
CATEGORIES = ("rank", "holdings", "quantities", "entries", "exits", "bought", "sold", "exposure", "cash", "nav")


class Close(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    session: str
    exposure: str
    holdings: dict[str, str]
    entries: list[str]
    exits: list[str]
    cash: str
    nav: str
    details: dict

    def check(self, day, digest):
        if self.session != day or self.details.get("inputs") != digest:
            raise ValueError("Decision does not match its session or input digest")
        evidence = [self.details.get(k) for k in ("rank", "bought", "sold")]
        for names in (self.entries, self.exits, *evidence):
            if (not isinstance(names, list) or any(not isinstance(s, str) or not s.strip() for s in names)
                    or len(set(names)) != len(names)):
                raise ValueError("Ambiguous security list")
        if any(items != sorted(items) for items in [self.entries, self.exits, *evidence[1:]]):
            raise ValueError("Expected sorted entry and exit lists")
        try:
            cash, nav, fraction = map(Decimal, (self.cash, self.nav, self.exposure))
            if (not cash.is_finite() or cash < 0 or not nav.is_finite() or nav <= 0
                    or not fraction.is_finite() or not 0 <= fraction <= 1
                    or any(not t.strip() or not Decimal(q).is_finite() or Decimal(q) <= 0
                           for t, q in self.holdings.items())):
                raise ValueError("Invalid exposure, valuation or position")
        except InvalidOperation as error:
            raise ValueError("Invalid decimal") from error


def _axis(days, digest):
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Expected a SHA-256 input digest")
    if not days or any(type(d) is not date for d in days) or tuple(sorted(set(days))) != tuple(days):
        raise ValueError("Expected distinct, increasing decision dates")
    return tuple(map(str, days))


def _checksum(run, engine, digest):
    return sha256(json.dumps([run, engine, digest], separators=(",", ":")).encode())


def record(path, days, digest, rows, *, engine):
    """Create one exclusive, owner-only trace and seal it only after the last decision."""
    sessions = _axis(days, digest)
    if engine not in ("legacy", "rebuild"):
        raise ValueError("Unknown engine")
    path = Path(path)
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    run = uuid4().hex
    checksum = _checksum(run, engine, digest)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN")
        db.execute("CREATE TABLE decisions (session TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        db.execute("CREATE TABLE seal (run TEXT, engine TEXT, inputs TEXT, checksum TEXT)")
        for day, row in zip(sessions, rows, strict=True):
            Close.model_validate(row).check(day, digest)
            payload = json.dumps(row, allow_nan=False, sort_keys=True, separators=(",", ":"))
            checksum.update(payload.encode())
            db.execute("INSERT INTO decisions VALUES (?, ?)", (day, payload))
        db.execute("INSERT INTO seal VALUES (?, ?, ?, ?)", (run, engine, digest, checksum.hexdigest()))


def _read(path, sessions, digest):
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    result = []
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("BEGIN")
        (run, arm, inputs, expected), = db.execute("SELECT run, engine, inputs, checksum FROM seal")
        if inputs != digest:
            raise ValueError("Wrong engine or input digest")
        checksum = _checksum(run, arm, digest)
        records = db.execute("SELECT session, payload FROM decisions ORDER BY session")
        for day, (session, payload) in zip(sessions, records, strict=True):
            if session != day:
                raise ValueError("Mismatched session axis")
            checksum.update(payload.encode())
            row = Close.model_validate_json(payload)
            row.check(day, digest)
            result.append(row)
        if checksum.hexdigest() != expected:
            raise ValueError("Decision trace changed")
    return run, arm, result


def _day(left, right):
    a, b = left.holdings, right.holdings
    quantities = sorted(t for t in a.keys() & b.keys() if Decimal(a[t]) != Decimal(b[t]))
    changed = dict(rank=left.details["rank"] != right.details["rank"], holdings=a.keys() != b.keys(),
                   bought=left.details["bought"] != right.details["bought"],
                   sold=left.details["sold"] != right.details["sold"],
                   quantities=bool(quantities), entries=left.entries != right.entries,
                   exits=left.exits != right.exits, exposure=Decimal(left.exposure) != Decimal(right.exposure),
                   cash=Decimal(left.cash) != Decimal(right.cash), nav=Decimal(left.nav) != Decimal(right.nav))
    return dict(session=left.session, legacy=left.model_dump(mode="json"), rebuild=right.model_dump(mode="json"),
                differences=[key for key in CATEGORIES if changed[key]], rank_compared=True,
                common_positions=len(a.keys() & b.keys()),
                only_legacy=sorted(a.keys() - b.keys()), only_rebuild=sorted(b.keys() - a.keys()),
                different_quantities=quantities, cash_delta=str(Decimal(right.cash) - Decimal(left.cash)),
                nav_delta=str(Decimal(right.nav) - Decimal(left.nav)))


def _summary(rows):
    counts = dict.fromkeys(CATEGORIES, 0)
    first = {}
    for row in rows:
        for key in row["differences"]:
            counts[key] += 1
            first.setdefault(key, row["session"])
    return dict(sessions=len(rows), first_difference=first, counts=counts,
                common_positions=sum(row["common_positions"] for row in rows),
                quantities_compared=sum(row["common_positions"] > 0 for row in rows),
                ranks_compared=sum(row["rank_compared"] for row in rows))


def compare(left_path, right_path, days, digest):
    """Return private daily details and aggregate counts. Deltas are rebuild minus legacy."""
    sessions = _axis(days, digest)
    legacy_id, l_engine, left = _read(left_path, sessions, digest)
    rebuilt_id, r_engine, right = _read(right_path, sessions, digest)
    if legacy_id == rebuilt_id:
        raise ValueError("Expected independent runs")
    if (l_engine, r_engine) != ("legacy", "rebuild"):
        raise ValueError("Expected legacy and rebuild engines in that order")
    daily = [_day(a, b) for a, b in zip(left, right, strict=True)]
    summary = _summary(daily)
    return dict(status="different" if summary["first_difference"] else "matched",
                digest=digest, **summary, daily=daily, phases={
                    "warmup": _summary([d for d in daily if d["session"] < FIRST_DECISION]),
                    "operating": _summary([d for d in daily if d["session"] >= FIRST_DECISION]),
                })
