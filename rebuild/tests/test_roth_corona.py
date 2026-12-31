"""Project synthetic Shared history without account files, market access or the deployed guest."""
from datetime import timedelta
import gzip
import importlib.util
from io import BytesIO
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from zipfile import ZipFile

import pytest

from aegis_backup import archive
from aegis_corona import projection
from deploy import aegis_context
from stocker_batch import aegis_books, aegis_journal as log
from test_aegis_archive_replay import TOOLS, case, launch, shared
import test_aegis_daily as sample
from test_aegis_paper_source import _controller
from test_ira_projection import _publish


def _tip(book):
    main = NS(book=NS(model_dump=lambda *, mode: book))
    state = dict(session=str(sample.DAY), books={aegis_books.MAIN: main},
                 assets={"id1": dict(sid="held", ticker="BRK.B"), "id2": dict(sid="new", ticker="NEW")})
    return NS(state=state, reading=NS(session=sample.DAY, target=0., exposure=.55))


def test_only_occupied_model_slots_and_numeric_cooldowns():
    book = dict(session=str(sample.DAY), holdings=[dict(slot=1, security_id="held", exit_reason="exit"),
                                                 dict(slot=3, security_id="held", exit_reason=None)],
                entries=[dict(slot=0, security_id="new")], cooling=[dict(slot=8, age=7)])
    tip = _tip(book)
    result = projection._slots(tip)
    assert len(result) == 20 and result[0] == dict(symbol=None, action="-", cooldown=0)
    assert result[1] == result[3] == dict(symbol="BRK.B", action="HOLD", cooldown=0)
    assert result[8] == dict(symbol=None, action="COOL", cooldown=14)
    assert [i for i, item in enumerate(result) if item["action"] != "-"] == [1, 3, 8]
    book["cooling"][0]["slot"] = 3
    with pytest.raises(ValueError):
        projection._slots(tip)
    book["cooling"].clear()
    tip.state["assets"]["id2"]["sid"] = "held"
    with pytest.raises(ValueError):
        projection._slots(tip)


def _epoch():
    # Flat synthetic marks match the archive fixture's helper seeds. Offset
    # one opening slightly so returning a static neutral image fails.
    days = [str(t.date()) for t in sample.CAL.sessions_window(sample.am.START, -80)]
    starts = [str(h.start) for h in _controller()[0].helpers]
    rows = {h: [dict(date=day, op=50000, nav=50000) for day in days] for h in starts}
    rows[starts[0]][-2]["op"] = 49600
    data = BytesIO()
    with ZipFile(data, "w") as z:
        z.writestr("books/sessions.txt", "\n".join(days))
        z.writestr("books/roster.csv", "family,start\n" + "".join(f"monthly,{s}\n" for s in starts))
        z.writestr("books/paths.json.gz", gzip.compress(log.encode(rows)))
        z.writestr("results/flags.csv", "case,roster,date,voters,affected,gated,peer_active,rates,combined\n"
                   + "".join(f"reviewed,K60,{s},60,0,0,0,0,0\n" for s in days))
    return data.getvalue()


def _packaged(tmp_path, monkeypatch):
    # Exercise the exact single-module layout accepted by the unchanged offline entry.
    bundle = tmp_path / "projection.py"
    bundle.write_bytes(Path(projection.field.__file__).read_bytes() + b"\n" + Path(projection.__file__).read_bytes())
    spec = importlib.util.spec_from_file_location("aegis_ira.projection", bundle)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    assert module.field is module and not hasattr(module, "paper_view")
    monkeypatch.setattr(module, "BOUNDARY", str(sample.am.START))
    return module


def test_offline_projection_checks_exact_generation_and_real_history(shared, tmp_path, monkeypatch):
    if not (TOOLS / "initdb").exists():
        pytest.skip("Local PostgreSQL 16 binaries unavailable")
    module = _packaged(tmp_path, monkeypatch)
    epoch = _epoch()
    shared.files["snapshot.zip"] = epoch
    monkeypatch.setitem(archive.capture.BOUNDARY, "snapshot.zip", (None, log.digest(epoch)))
    folder, pins = _publish(tmp_path, shared, monkeypatch)
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    now = sample.CAL.session_close(sample.DAY).to_pydatetime() + timedelta(hours=1)
    expires = sample.CAL.session_close(shared.tip.reading.next_open).to_pydatetime() + timedelta(minutes=45)
    monkeypatch.setattr(aegis_context, "_clock", lambda: now)
    row = module.project(folder, pins)
    assert row.keys() == pins.keys() | {"days", "slots", "target", "deadline"}
    assert all(row[k] == v for k, v in pins.items())
    assert row["deadline"] == int(expires.timestamp() * 1000) and row["target"] == shared.tip.reading.target
    assert len(row["slots"]) == 20 and len(row["days"]) == 16
    assert all(len(day["scores"]) == 60 and day["affected"] == 0 for day in row["days"])
    assert row["days"][-1]["date"] == pins["close"] and row["days"][-1]["scores"][0] == -800
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
    for change in [dict(lineage="e" * 64), dict(close=str(sample.am.START)), dict(private="unexpected")]:
        with pytest.raises(ValueError):
            module.project(folder, dict(pins, **change))
    clock = iter((now, expires))
    monkeypatch.setattr(aegis_context, "_clock", lambda: next(clock))
    with pytest.raises(ValueError):
        module.project(folder, pins)
