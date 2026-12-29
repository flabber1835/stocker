"""Frozen ownership needs both closes, even across a weekend and a change of helpers."""

from datetime import date
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

import numpy as np
import pytest

from deploy import aegis_ownership as proof


FIRST, BEFORE, EX, END = "2026-10-29", "2026-10-30", "2026-11-02", "2026-11-03"
DAY = date.fromisoformat(EX)


def _arrays(items):
    raw = BytesIO()
    np.savez(raw, **items)
    return raw.getvalue()


def _snapshot(tmp_path, monkeypatch, *, owner=None, fault=""):
    monkeypatch.setattr(proof, "START", date.fromisoformat(FIRST))
    monkeypatch.setattr(proof.aegis_max, "BOUNDARY", date.fromisoformat(END))
    path = tmp_path / "reviewed.zip"
    sessions = [FIRST, BEFORE, EX, END]
    roster = ["family,name,start,end", f"direct,main,{FIRST},{END}",
              f"monthly,launch,{EX},{END}", f"historical,retiring,{BEFORE},{BEFORE}"]
    index = ["start,end,sessions", f"{FIRST},{END},4", f"{EX},{END},2", f"{BEFORE},{BEFORE},1"]
    names = ["sid,ticker", "1,OTHER", "7,STOCK"]
    if fault == "alias":
        names.append("8,STOCK")
    if fault == "reused":
        names.append("7,SECOND")
    if fault == "calendar":
        sessions.remove(BEFORE)
    if fault == "roster":
        roster.pop(2)
    if fault == "index":
        index.pop()
    held = {k: np.zeros((n, 20), dtype="<u2") for k, n in [(FIRST, 4), (EX, 2), (BEFORE, 1)]}
    held[FIRST][:, 0] = 1
    if owner:
        held[owner[0]][owner[1], 0] = 7
    qty = {key: (values > 0).astype("<f8") for key, values in held.items()}
    if fault == "missing":
        del held[EX]
    if fault == "rows":
        held[EX] = held[EX][:-1]
    if fault == "padding":
        qty[EX][0, 0] = .001
    if fault == "quantity":
        qty[FIRST][1, 0] = np.nan
    with ZipFile(path, "w") as archive:
        archive.writestr("inputs/symbols.csv", "\n".join(names))
        archive.writestr("books/sessions.txt", "\n".join(sessions))
        archive.writestr("books/roster.csv", "\n".join(roster))
        archive.writestr("books/book-index.csv", "\n".join(index))
        archive.writestr("books/held.npz", _arrays(held))
        archive.writestr("books/qty.npz", _arrays(qty))
    monkeypatch.setattr(proof.aegis_max, "FROZEN", sha256(path.read_bytes()).hexdigest())
    return path


def test_only_the_two_matching_rows_count_and_the_archive_is_reverified(tmp_path, monkeypatch):
    path = _snapshot(tmp_path, monkeypatch, owner=(FIRST, 0))
    assert proof.unheld(path, DAY, "7", "STOCK")
    assert not proof.unheld(path, date.fromisoformat(BEFORE), "7", "STOCK")
    assert not proof.unheld(path, DAY, "1", "STOCK")
    assert not proof.unheld(path, DAY, "7", "OTHER")
    assert not proof.unheld(path, DAY, "8", "UNKNOWN")
    assert not proof.unheld(path, date.fromisoformat(FIRST), "7", "STOCK")
    assert not proof.unheld(path, date(2026, 11, 1), "7", "STOCK")
    assert not proof.unheld(path, date(2026, 11, 4), "7", "STOCK")
    assert not proof.unheld(tmp_path / "absent.zip", DAY, "7", "STOCK")
    path.write_bytes(path.read_bytes() + b"changed")
    assert not proof.unheld(path, DAY, "7", "STOCK")


@pytest.mark.parametrize("owner", [(FIRST, 1), (FIRST, 2), (EX, 0), (BEFORE, 0)])
def test_ownership_on_either_close_or_in_any_book_blocks(tmp_path, monkeypatch, owner):
    path = _snapshot(tmp_path, monkeypatch, owner=owner)
    assert not proof.unheld(path, DAY, "7", "STOCK")


@pytest.mark.parametrize("fault", ["alias", "reused", "calendar", "roster", "index", "missing",
                                   "rows", "padding", "quantity"])
def test_incomplete_or_ambiguous_pinned_evidence_is_no_proof(tmp_path, monkeypatch, fault):
    path = _snapshot(tmp_path, monkeypatch, fault=fault)
    assert not proof.unheld(path, DAY, "7", "STOCK")


@pytest.mark.parametrize("fault", ["", "uuid", "previous", "tip", "digest", "gap", "absent", "warm",
                                   "voter", "missing_mark", "before", "during", "quantity", "symbol"])
def test_later_pair_uses_every_link_and_every_helper(tmp_path, fault):
    from stocker_batch import aegis_journal as ledger

    sid = "00000000-0000-0000-0000-000000000007" if fault == "uuid" else "7"
    end = date(2026, 12, 30)
    dates = [s.date() for s in proof.closing_calendar(end).sessions_in_range(proof.START, end)]
    launches = [str(d) for i, d in enumerate(dates) if i and d.month != dates[i - 1].month]
    helpers = launches[-62:]
    positions = {name: [] for name in [str(proof.START), *helpers]}
    portfolio = SimpleNamespace(book=SimpleNamespace(holdings=[]), model_dump=lambda **kw: {})
    state = dict(session=str(end), assets={"key": dict(sid=sid, ticker="STOCK")},
                 books={key: portfolio for key in positions})
    lineage = "0" * 64
    folder = tmp_path / "history"
    folder.mkdir()
    for i, day in enumerate(dates[-3:]):
        row = dict(session=str(day), previous=lineage, version=ledger.VERSION,
                   checkpoint=ledger.digest(ledger.serialize(state)), positions=positions.copy(),
                   close=dict(session=str(day), helpers=dict.fromkeys(helpers, {})),
                   ballot=dict.fromkeys(helpers[:60], False))
        if (i, fault) in ((0, "before"), (1, "during")):
            row["positions"][helpers[-1]] = [[0, sid, ".0001"]]
        if i == 1:
            if fault == "previous":
                row["previous"] = "b" * 64
            if fault == "warm":
                row["positions"].pop(helpers[-1])
            if fault == "voter":
                row["ballot"].pop(helpers[0])
            if fault == "missing_mark":
                row["close"]["helpers"].pop(helpers[-1])
            if fault == "quantity":
                row["positions"][helpers[0]] = [[0, "1", "NaN"]]
        if i == 2 and fault == "tip":
            row["checkpoint"] = "f" * 64
        raw = ledger.encode(row)
        if fault != "gap" or i != 1:
            ledger.write(folder / f"{day}.json", raw)
        lineage = ledger.digest(raw)
    if fault == "digest":
        lineage = "c" * 64
    ex_date = dates[-3] if fault == "absent" else dates[-2]
    symbol = "OTHER" if fault == "symbol" else "STOCK"
    result = proof.proof(None, tmp_path, state, ex_date, sid, symbol, lineage=lineage)
    assert result is (fault in ("", "uuid"))
