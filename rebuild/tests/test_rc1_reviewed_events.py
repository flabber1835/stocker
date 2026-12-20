from dataclasses import replace
from datetime import date
from decimal import Decimal
import json
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import execution, rc1_collect, rc1_formation as formation
from stocker_batch.planning import PlanningRefused, closing_calendar
from test_rc1_rehearsal_actions import rehearsal
from test_v3_feed import ID


def _cash_takeover(r):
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
    return sid, state, review, move


@pytest.mark.parametrize("legacy", [False, True])
def test_retired_cash_takeover_rechecked_before_posting(rehearsal, legacy):
    r = rehearsal
    sid, _, review, move = _cash_takeover(r)
    original, = r.actions["cash_mergers"]
    r.review["settlement"] = dict(reviews=[review], movements=[move])
    r.close()
    prior = r.day
    assert sid not in r.plan["action_tickers"]
    if legacy:
        r.db.execute("UPDATE stocker_sim.opening_actions SET evidence=evidence-'cash_versions' WHERE session=%s",
                     (prior,))
    r.next()
    payment = dict(account=str(r.account), session=str(r.day), action_id=ID, activity_id="paid",
                   security_id=sid, amount="6562.5", balance="6562.5", status="posted")
    r.review["settlement"] = dict(postings=[payment])
    future = str(rc1_collect.closing_calendar(r.day).next_session(r.day).date())
    if not legacy:
        r.actions = dict(cash_mergers=[original | dict(process_date=str(r.day))])
        assert r.run().get("reason") == "RC1_PRIOR_ACTION_CONFLICT"
    for change in (dict(rate=Decimal("421")), dict(effective_date=future), dict(payable_date=future),
                   dict(acquiree_symbol="RENAMED"), dict(acquiree_cusip="999999999")):
        r.actions = dict(cash_mergers=[original | change])
        result = r.run()
        assert (result.get("reason"), r.cash()) == ("RC1_PRIOR_ACTION_CONFLICT", 0)
        assert rc1_collect.latest(r.db)[0] == prior
        assert r.db.execute("SELECT activity_id FROM stocker_sim.claims WHERE action_id=%s", (ID,)).fetchone() == (None,)
    r.actions = dict(cash_mergers=[original])
    r.close()
    assert r.cash() == Decimal("6562.5")


def test_cash_takeover_marks_departing_leader_without_a_sale(rehearsal, monkeypatch):
    r = rehearsal
    sid, state, review, move = _cash_takeover(r)
    assert r.run(settlement=dict(reviews=[review]))["status"] == "blocked"
    assert r.run(settlement=dict(movements=[move]))["status"] == "blocked"
    r.review["settlement"] = dict(reviews=[review], movements=[move])
    simulate = execution.run_simulated_open

    def altered(*args, **kwargs):
        result = simulate(*args, **kwargs)
        r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET leader_marks=jsonb_build_object(%s::text, 421) "
                     "WHERE session=%s", (sid, r.day))
        return result

    with monkeypatch.context() as changed:
        changed.setattr(execution, "run_simulated_open", altered)
        assert r.run()["reason"] == "RC1_LEADER_REVIEW_REQUIRED"
        assert rc1_collect.latest(r.db)[0] != r.day
        changed.setattr(execution, "run_simulated_open", Mock(side_effect=AssertionError("changed cash mark")))
        assert r.run()["reason"] == "RC1_LEADER_REVIEW_REQUIRED"
        plan, = r.db.execute("SELECT plan_digest FROM stocker_rebuild.rc1_rehearsal WHERE session=%s",
                             (r.day,)).fetchone()
        assert simulate(r.dsn, r.day, v3_digest=plan)["reason"] == "RC1_LEADER_REVIEW_REQUIRED"
    r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET leader_marks=jsonb_build_object(%s::text, 420.0) "
                 "WHERE session=%s", (sid, r.day))
    saved, = r.db.execute("SELECT evidence FROM stocker_sim.opening_actions WHERE session=%s", (r.day,)).fetchone()
    r.db.execute("UPDATE stocker_sim.opening_actions SET evidence=evidence-'terminal_pin' WHERE session=%s", (r.day,))
    assert simulate(r.dsn, r.day, v3_digest=plan)["reason"] == "RC1_LEADER_REVIEW_REQUIRED"
    r.db.execute("UPDATE stocker_sim.opening_actions SET evidence=%s::jsonb WHERE session=%s",
                 (json.dumps(saved), r.day))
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


@pytest.mark.parametrize("index,closed", [(299, date(2026, 12, 12)), (300, date(2026, 12, 12)),
                                          (299, date(2026, 12, 25))])
def test_non_session_dividend_cannot_disappear_from_formation(monkeypatch, tmp_path, index, closed):
    cal = closing_calendar(closed)
    first = cal.date_to_session(closed, direction="previous")
    start = cal.sessions_window(first, -(index + 1))[0]
    axis = list(cal.sessions_window(start, 426).date)
    assert axis[index] < closed < axis[index + 1]
    asset = Mock(asset_id=UUID(int=3))
    monkeypatch.setattr(formation.inputs, "batches", lambda *args: [(None, {"A": asset})])
    monkeypatch.setattr(formation.inputs, "freeze", Mock())
    monkeypatch.setattr(formation.rc1_reference, "Reader", Mock())
    with pytest.raises(PlanningRefused, match="trading session"):
        formation._distributions(tmp_path, axis, {}, dict(cash_dividends=[
            dict(symbol="A", ex_date=str(closed))]), {"A": asset}, None, None)
