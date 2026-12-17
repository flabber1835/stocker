"""Falsifiers for read-only simulator recovery. No account, market or broker access."""

from decimal import Decimal
from unittest.mock import Mock

import pytest

from stocker_batch import execution
from test_rc1_rehearsal_actions import rehearsal as rehearsal
from test_rc1_restart import counts, recover, sealed as sealed
from test_v3_feed import CASH, ID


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


def test_mark_uses_only_posted_cash_and_includes_bills_after_resize(rehearsal):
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
    r.next("320")
    r.close()
    assert r.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id='BIL'").fetchone()[0] > 0
    assert recover(r)["status"] == "ready"
