"""Falsifiers for read-only simulator recovery. No account, market or broker access."""

from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import execution, figi, figi_cache, rc1_collect, rc1_project, rc1_report, v3_history
from stocker_batch.planning import PlanningRefused
from test_figi import ROW, asset
from test_rc1_rehearsal_actions import rehearsal as rehearsal
from test_rc1_restart import counts, recover, sealed as sealed
from test_v3_feed import CASH, ID, listing


@pytest.mark.parametrize("damage", ["cash", "position", "equity", "lost", "changed", "id", "offset"])
def test_bad_simulated_journal_stops_before_replay(rehearsal, damage):
    r = rehearsal
    assert recover(r)["status"] == "ready"
    oid, sid = r.db.execute("SELECT client_order_id, security_id FROM stocker_sim.fills LIMIT 1").fetchone()
    if damage == "cash":
        r.db.execute("UPDATE stocker_sim.cash SET balance=balance+1")
    elif damage == "equity":
        r.db.execute("UPDATE stocker_sim.closing_equity SET equity=equity+1 WHERE session=%s", (r.day,))
    elif damage == "lost":
        r.db.execute("DELETE FROM stocker_sim.fills WHERE client_order_id=%s", (oid,))
    elif damage == "changed":
        r.db.execute("UPDATE stocker_sim.fills SET shares=shares+1 WHERE client_order_id=%s", (oid,))
    elif damage == "id":
        r.db.execute("DELETE FROM stocker_sim.order_ids WHERE client_order_id=%s", (oid,))
    else:
        r.db.execute("UPDATE stocker_sim.positions SET shares=shares-1 WHERE security_id=%s", (sid,))
        if damage == "offset":
            # A matching net liquidation value cannot establish the correct positions.
            r.db.execute("UPDATE stocker_sim.cash SET balance=balance+400")
    before = counts(r)
    for apply in False, True:
        result = recover(r, apply)
        assert result["status"] == "blocked" and result["replayed"] == 0 and result["last_verified"] is None
        assert counts(r) == before


def test_restart_checks_prepared_fill_without_resolving_unknown(sealed, monkeypatch):
    r = sealed
    with monkeypatch.context() as crash:
        crash.setattr(execution, "finish", Mock(side_effect=OSError("crash after simulated fill")))
        assert recover(r, True)["status"] == "blocked"
    assert counts(r) == (1, 1, 1)
    assert recover(r)["status"] == "ready"
    assert r.db.execute("SELECT result->>'status' FROM stocker_rebuild.open_intents").fetchall() == [("unknown",)]
    r.db.execute("UPDATE stocker_sim.cash SET balance=balance+1")
    assert recover(r, True)["status"] == "blocked"
    assert counts(r) == (1, 1, 1)
    r.db.execute("UPDATE stocker_sim.cash SET balance=balance-1")
    assert recover(r, True)["replayed"] == 4
    assert counts(r) == (5, 4, 20)


def test_prepared_split_requires_original_movement(rehearsal, monkeypatch):
    r = rehearsal
    r.next()
    sid, listing = next(iter(r.directory.items()))
    r.actions = {"forward_splits": [dict(id=ID, symbol=listing["ticker"], cusip=listing["cusip"],
                                         old_rate=Decimal(1), new_rate=Decimal(2),
                                         process_date=str(r.day), ex_date=str(r.day))]}
    move = dict(account=str(r.account), session=str(r.day), action_id=ID, security_id=sid,
                before="15.625", after="31.25", status="confirmed")
    r.review["settlement"] = dict(movements=[move])
    with monkeypatch.context() as crash:
        crash.setattr(execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
        assert r.run()["reason"] == "RC1_OPENING_UNRESOLVED"
    # Even mutually consistent journal rows have to match the pinned settlement.
    other = str(UUID(int=506))
    assert r.db.execute("UPDATE stocker_sim.action_ids SET action_id=%s WHERE action_id=%s",
                        (other, ID)).rowcount == 1
    assert r.db.execute("""
        UPDATE stocker_sim.opening_actions
        SET evidence=jsonb_set(jsonb_set(evidence, '{terms,0,action}', to_jsonb(%s::text)),
                               '{movements,0,action_id}', to_jsonb(%s::text))
        WHERE session=%s
    """, (other, other, r.day)).rowcount == 1
    simulated = Mock(return_value={"status": "unknown"})
    monkeypatch.setattr(execution, "run_simulated_open", simulated)
    assert r.run()["status"] == "blocked"
    simulated.assert_not_called()


def test_changed_latest_mark_blocks_report_retry_sizing_and_next_stage(rehearsal):
    r = rehearsal
    key, equity = r.db.execute("""
        SELECT plan_request_id, equity FROM stocker_sim.closing_equity WHERE session=%s
    """, (r.day,)).fetchone()
    assert Decimal(rc1_report.report(r.dsn, r.day)["simulator_equity"]) == equity
    assert v3_history.slot_limit(r.db, key, r.day) == v3_history.slot_budget(equity)
    r.db.execute("UPDATE stocker_sim.closing_equity SET equity=equity+123 WHERE session=%s", (r.day,))
    before = counts(r)
    assert rc1_report.report(r.dsn, r.day) == dict(
        status="blocked", mode="shadow", session=str(r.day), reason="RC1_RESTART_CONFLICT")
    with pytest.raises(PlanningRefused):
        v3_history.slot_limit(r.db, key, r.day)
    with pytest.raises(PlanningRefused):
        rc1_project.project(r.db, r.day, r.account)
    r.next()
    assert r.run()["reason"] == "RC1_RESTART_CONFLICT"
    assert counts(r) == before


def test_mark_uses_only_posted_cash_and_includes_bills_after_resize(rehearsal, monkeypatch):
    r = rehearsal
    r.next()
    sid, item = next(iter(r.directory.items()))
    payable = "2026-12-11"
    r.actions = {"cash_dividends": [dict(CASH, symbol=item["ticker"], cusip=item["cusip"], rate=Decimal("0.4395"),
                                         ex_date=str(r.day), process_date=payable, payable_date=payable)]}
    r.review["ordinary"][sid] = dict(per_share="0.4395", payable=payable)
    r.close()
    assert r.cash() == 0 and recover(r)["status"] == "ready"
    r.next("320")
    r.review["settlement"] = dict(postings=[dict(account=str(r.account), session=payable, action_id=ID,
                                                activity_id="credit", security_id=sid, amount="6.87",
                                                balance="6.87", status="posted")])
    assert r.close() == "0.55"
    assert r.cash() == Decimal("6.87") and recover(r)["status"] == "ready"
    prior = r.day
    original = rc1_report.report(r.dsn, prior)
    assert original["status"] == "observed"
    r.next("320")
    with monkeypatch.context() as crash:
        crash.setattr(rc1_collect, "collect", Mock(side_effect=OSError("stop after resize")))
        assert r.run()["status"] == "blocked"
    assert r.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id='BIL'").fetchone()[0] > 0
    assert rc1_report.report(r.dsn, prior) == original
    r.db.execute("UPDATE stocker_sim.closing_equity SET equity=equity+123 WHERE session=%s", (prior,))
    assert rc1_report.report(r.dsn, prior)["reason"] == "RC1_RESTART_CONFLICT"
    assert r.run()["reason"] == "RC1_RESTART_CONFLICT"
    r.db.execute("UPDATE stocker_sim.closing_equity SET equity=equity-123 WHERE session=%s", (prior,))
    r.close()
    assert recover(r)["status"] == "ready"
    # Verify the old BIL mark even when collection replaces the rolling panel.
    r.next("321")
    bill, = figi.inventory([asset("BIL", 902)])
    r.directory["BIL"] = listing(r.day, ticker=bill.ticker, asset_id=bill.asset_id,
                                 cusip="000009027").model_dump(mode="json")
    # The first opening with a bill position needs independent dated inventory evidence.
    before = counts(r)
    assert r.run()["reason"] == "RC1_BILL_REVIEW_REQUIRED"
    assert counts(r) == before
    row = dict(ROW, ticker=bill.ticker, securityType="ETP", securityType2="ETF",
               compositeFIGI="BBG000000902", shareClassFIGI="BBG000000903")
    entry = figi_cache.Entry(bill, r.day, figi.decide(bill, {"data": [row]}), r.day)
    r.catalog = figi_cache.Catalog(r.day, r.catalog.entries | {bill.asset_id: entry})
    r.catalogs[r.day] = r.catalog
    r.close()
    latest = Mock(wraps=rc1_collect.latest)
    verify = Mock(wraps=rc1_collect.verify_capture)
    monkeypatch.setattr(rc1_collect, "latest", latest)
    monkeypatch.setattr(rc1_collect, "verify_capture", verify)
    assert rc1_report.report(r.dsn, r.day)["status"] == "observed"
    assert latest.call_count == verify.call_count == 1
    r.db.execute("UPDATE stocker_sim.closing_equity SET equity=equity+1 WHERE session=%s", (r.day,))
    assert rc1_report.report(r.dsn, r.day)["reason"] == "RC1_RESTART_CONFLICT"
