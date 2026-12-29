"""Prove a listing was absent across a historical ex-date using only the pinned v7 books."""

import csv
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from uuid import UUID
from zipfile import BadZipFile, ZipFile

import numpy as np

from deploy import aegis_max
from stocker_batch.aegis_max import MATURITY, SEATS, START
from stocker_batch.json_fields import unique_keys
from stocker_batch.planning import closing_calendar


def require(ok):
    if not ok:
        raise ValueError("Incomplete frozen ownership evidence")


def _coverage(archive, sessions):
    """Check every indexed path, including launches or retirements between closes."""
    index = aegis_max.rows(archive, "books/book-index.csv")
    roster = aegis_max.rows(archive, "books/roster.csv")
    paths = {r["start"]: r for r in index}
    require(len(paths) == len(index) and paths.keys() == {r["start"] for r in roster})
    expected = {day for prior, day in zip(sessions, sessions[1:])
                if day > str(START) and day[:7] != prior[:7]}
    monthly = [r for r in roster if r["family"] == "monthly"]
    main, = [r for r in roster if r["family"] == "direct" and r["name"] == "main"]
    require(main["start"] == str(START) and len(monthly) == len(expected)
            and {r["start"] for r in monthly} == expected
            and all(r["end"] == str(aegis_max.BOUNDARY) for r in [main, *monthly]))
    offsets = {day: i for i, day in enumerate(sessions)}
    for row in roster:
        require(row["start"] <= row["end"] <= paths[row["start"]]["end"])
    spans = {}
    for start, row in paths.items():
        first, last = offsets[start], offsets[row["end"]]
        require(first <= last and last - first + 1 == int(row["sessions"]))
        spans[start] = first, last
    return spans


def _absent(archive, ex_date, sid, symbol):
    symbols = aegis_max.rows(archive, "inputs/symbols.csv")
    match, = [row for row in symbols if row["ticker"] == symbol or row["sid"] == sid]
    require(match["ticker"] == symbol and match["sid"] == sid and 0 < int(sid) <= 65535)
    sessions = archive.read("books/sessions.txt").decode().splitlines()
    calendar = closing_calendar(ex_date)
    require(sessions[-1] == str(aegis_max.BOUNDARY) and sessions == [
        str(s.date()) for s in calendar.sessions_in_range(sessions[0], sessions[-1])])
    current = sessions.index(str(ex_date))
    spans = _coverage(archive, sessions)
    with (np.load(BytesIO(archive.read("books/held.npz")), allow_pickle=False) as ids,
          np.load(BytesIO(archive.read("books/qty.npz")), allow_pickle=False) as quantities):
        for data in (ids, quantities):
            require(len(data.files) == len(spans) and set(data.files) == spans.keys())
        for start, (first, last) in spans.items():
            if last < current - 1 or first > current:
                continue
            held, qty = ids[start], quantities[start]
            require(held.shape == qty.shape == (last - first + 1, 20)
                    and held.dtype == "<u2" and qty.dtype == "<f8")
            window = slice(max(0, current - 1 - first), current + 1 - first)
            names, shares = held[window], qty[window]
            require(np.isfinite(shares).all() and (shares >= 0).all()
                    and np.array_equal(names > 0, shares > 0))
            if int(sid) in names:
                return False
    return True


def unheld(snapshot: Path, ex_date: date, sid: str, symbol: str) -> bool:
    """Read both closes in one pass. Never reuse a pathname as proof of its contents."""
    if (type(ex_date) is not date or not START < ex_date <= aegis_max.BOUNDARY
            or not isinstance(sid, str) or not isinstance(symbol, str) or not symbol):
        return False
    try:
        data = snapshot.read_bytes()
        if sha256(data).hexdigest() != aegis_max.FROZEN:
            return False
        with ZipFile(BytesIO(data)) as archive:
            return _absent(archive, ex_date, sid, symbol)
    except (BadZipFile, OSError, EOFError, ValueError, TypeError, IndexError, KeyError, csv.Error):
        return False


def _id(value):
    if not isinstance(value, str) or not value:
        return False
    if value.isdecimal():
        return value == str(int(value)) and int(value) > 0
    return str(UUID(value)) == value and UUID(value).int > 0


def _roster(launches, index, count):
    ready = [key for i, key in launches if i <= index - MATURITY + count]
    warming = {key for i, key in launches if index - MATURITY + count < i <= index}
    voters = set(ready[-SEATS:])
    require(len(voters) == SEATS)
    return voters, voters | warming


def _journal(root, state, ex_date, sid, symbol, lineage):
    from stocker_batch import aegis_journal as ledger

    day = date.fromisoformat(state["session"])
    require(_id(sid) and isinstance(symbol, str) and symbol and ex_date <= day)
    asset, = [v for v in state["assets"].values() if v["sid"] == sid or v["ticker"] == symbol]
    require((asset["sid"], asset["ticker"]) == (sid, symbol))
    dates = [s.date() for s in closing_calendar(day).sessions_in_range(START, day)]
    ex = dates.index(ex_date)
    require(dates[ex - 1] > aegis_max.BOUNDARY)
    launches = [(i, str(d)) for i, d in enumerate(dates) if i and dates[i - 1].month != d.month]
    for i in range(len(dates) - 1, ex - 2, -1):
        session = str(dates[i])
        raw = ledger.read(root / "history" / f"{session}.json")
        require(lineage is None or ledger.digest(raw) == lineage)
        row = json.loads(raw, object_pairs_hook=unique_keys)
        require(row["version"] == ledger.VERSION and row["session"] == row["close"]["session"] == session)
        lineage = row["previous"]
        require(isinstance(lineage, str) and len(lineage) == 64 and bytes.fromhex(lineage).hex() == lineage)
        positions = row["positions"]
        if dates[i] == day:
            require(row["checkpoint"] == ledger.digest(ledger.serialize(state))
                    and positions == ledger._positions(state))
        voters, marked = _roster(launches, i, 0)
        _, retained = _roster(launches, i, 1)
        require(row["ballot"].keys() == voters and row["close"]["helpers"].keys() == marked
                and positions.keys() == retained | {str(START)})
        if i <= ex:
            require(marked == retained)
            for lots in positions.values():
                require(isinstance(lots, list) and len(lots) <= 20)
                slots = set()
                for slot, name, amount in lots:
                    require(type(slot) is int and 0 <= slot < 20 and slot not in slots
                            and _id(name) and name != sid and isinstance(amount, str)
                            and Decimal(amount).is_finite() and Decimal(amount) > 0)
                    slots.add(slot)
    return True


def proof(snapshot, root, state, ex_date, sid, symbol, *, lineage=None):
    """The caller supplies the verified predecessor under the journal lock."""
    if type(ex_date) is not date:
        return False
    if ex_date <= aegis_max.BOUNDARY:
        return unheld(snapshot, ex_date, sid, symbol)
    try:
        return _journal(root, state, ex_date, sid, symbol, lineage)
    except (ArithmeticError, OSError, ValueError, TypeError, IndexError, KeyError, AttributeError):
        return False
