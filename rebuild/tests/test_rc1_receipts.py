"""Bounded reads of opening evidence without dropping simulator outcomes."""

from unittest.mock import Mock

import pytest

from stocker_batch import rc1_integrity
from stocker_batch.planning import PlanningRefused
from test_rc1_rehearsal_actions import rehearsal
from test_rc1_restart import recover, sealed


def test_replay_streams_ordered_openings_in_groups(sealed, monkeypatch):
    r = sealed
    assert recover(r, True)["replayed"] == 4
    db = Mock(wraps=r.db)
    equity = rc1_integrity.verify_current(db, r.account)
    assert any(call.kwargs.get("name") for call in db.cursor.call_args_list)
    from stocker_batch import rc1_receipts

    def batches():
        return [len(call.args[1][0]) for call in db.execute.call_args_list
                if "plan_request_id = ANY" in call.args[0]]

    assert batches() == [4]
    monkeypatch.setattr(rc1_receipts, "GROUP_SIZE", 2)
    db.reset_mock()
    assert rc1_integrity.verify_current(db, r.account) == equity
    assert batches() == [2, 2]
    # Evidence from a later page cannot be skipped after a successful first page.
    r.db.execute("UPDATE stocker_sim.opening_actions SET evidence='{}' WHERE session=%s", (r.days[-1],))
    with pytest.raises(PlanningRefused):
        rc1_integrity.verify_current(db, r.account)
    assert not r.db.execute("SELECT FROM pg_cursors WHERE name='rc1_openings'").fetchall()


@pytest.mark.parametrize("damage", ["orphan", "double", "swapped"])
def test_global_and_per_order_checks_agree_on_registration(rehearsal, damage):
    r = rehearsal
    oid, sid = r.db.execute("SELECT client_order_id, security_id FROM stocker_sim.fills LIMIT 1").fetchone()
    if damage == "swapped":
        r.db.execute("UPDATE stocker_sim.order_ids SET client_order_id='other' WHERE client_order_id=%s", (oid,))
    else:
        if damage == "orphan":
            oid = "orphan"
            r.db.execute("INSERT INTO stocker_sim.order_ids VALUES (%s)", (oid,))
        r.db.execute("""INSERT INTO stocker_sim.rejections(client_order_id, security_id, shares)
                        VALUES (%s, %s, 1)""", (oid, sid))
    with pytest.raises(PlanningRefused) as refusal:
        rc1_integrity.verify_current(r.db, r.account)
    assert refusal.value.reason == "RC1_RESTART_CONFLICT"
