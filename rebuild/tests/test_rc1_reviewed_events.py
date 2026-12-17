from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_formation as formation
from stocker_batch.planning import PlanningRefused
from test_rc1_rehearsal_actions import rehearsal
from test_v3_feed import ID


def test_cash_takeover_marks_departing_leader_without_a_sale(rehearsal):
    r = rehearsal
    r.next()
    state = r.plan["measurement_state"]
    sid = min(r.directory.keys() & state["prices"].keys())
    old = r.directory[sid]
    ticker = old["ticker"]
    entries = r.catalog.entries.copy()
    del entries[UUID(sid)], r.prices.equities[ticker]
    r.catalog = r.catalogs[r.day] = replace(r.catalog, entries=entries)
    r.actions = dict(cash_mergers=[dict(id=ID, effective_date=str(r.day), process_date=str(r.day),
                                        acquiree_symbol=ticker, acquiree_cusip=old["cusip"], rate=Decimal("420"))])
    review = dict(reference="independent terms", effective=str(r.day),
                  terms=dict(kind="cash", security_id=sid, cash_per_share="420", delay=1))
    move = dict(account=str(r.account), security_id=sid, session=str(r.day), action_id=ID,
                before="15.625", after="0", status="confirmed")
    assert r.run(settlement=dict(reviews=[review]))["status"] == "blocked"
    assert r.run(settlement=dict(movements=[move]))["status"] == "blocked"
    r.review["settlement"] = dict(reviews=[review], movements=[move])
    r.close()
    assert sid not in r.plan["action_tickers"]
    assert r.plan["measurement_state"]["levels"][-1] == pytest.approx(state["levels"][-1] * (1 + .05 / 25))
    assert r.cash() == 0 and r.db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
    assert r.db.execute("SELECT amount FROM stocker_sim.claims WHERE security_id=%s", (sid,)).fetchone() == (6562.5,)


def test_reviewed_rename_keeps_history_through_repeated_capture(rehearsal):
    r = rehearsal
    r.next()
    sid = min(r.directory)
    listing = r.directory[sid]
    key = UUID(sid)
    old, new = listing["ticker"], "UPDATED"
    item = r.catalog.entries[key]
    renamed = replace(item, asset=item.asset.model_copy(update=dict(ticker=new)), observed=r.day, since=r.day)
    r.catalog = r.catalogs[r.day] = replace(r.catalog, entries=r.catalog.entries | {key: renamed})
    r.prices.equities[new] = r.prices.equities.pop(old)
    listing["ticker"] = new
    change = dict(id=ID, old_symbol=old, new_symbol=new, process_date=str(r.day),
                  old_cusip=listing["cusip"], new_cusip=listing["cusip"])
    r.actions = dict(name_changes=[change])
    review = dict(security_id=sid, previous=old, effective=str(r.day), provider_id=ID, reference="confirmed")
    assert r.run()["status"] == "blocked"
    assert r.run(settlement=dict(renames=[review | dict(previous="BAD")]))["status"] == "blocked"
    r.review["settlement"] = dict(renames=[review])
    r.close()
    assert r.plan["action_tickers"][sid] == new
    r.next()
    r.directory[sid]["cusip"] = listing["cusip"]
    r.actions = dict(name_changes=[change])
    r.close()
    assert r.plan["action_tickers"][sid] == new
    assert r.db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)


def test_saturday_dividend_cannot_disappear_from_formation(monkeypatch, tmp_path):
    first = date(2026, 12, 11)
    axis = [first] * 301 + [first + timedelta(days=3)]
    asset = Mock(asset_id=UUID(int=3))
    monkeypatch.setattr(formation.inputs, "batches", lambda *args: [(None, {"A": asset})])
    monkeypatch.setattr(formation.inputs, "freeze", Mock())
    monkeypatch.setattr(formation.rc1_reference, "Reader", Mock())
    with pytest.raises(PlanningRefused, match="trading session"):
        formation._distributions(tmp_path, axis, {}, dict(cash_dividends=[
            dict(symbol="A", ex_date="2026-12-12")]), {"A": asset}, None, None)
