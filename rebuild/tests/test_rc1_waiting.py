"""An old simulator cash delay must be proved closed before PAPER recovery."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_waiting as waiting
from stocker_batch.planning import PlanningRefused
from test_rc1_catchup import CLOSE, context, preview
from test_rc1_targets import N


def delay(monkeypatch, *, cancel=False):
    db, _, plans, _ = context(monkeypatch, ("1", "0" if cancel else "1", "0"))
    for plan in plans[1:]:
        book = plan["shadow_book"]
        entry = book["entries"].pop()
        book["holdings"].append(dict(slot=entry["slot"], security_id=str(N), issuer_id=entry["issuer_id"],
                                     shares="0.5", entry_signal="100"))
    item = dict(slot=entry["slot"], security_id=str(N), notional="50")
    plans[1]["deferred"] = [item]
    orders = {} if cancel else {"1": dict(security_id=str(N), intended="50", notional="30", starting_shares="0")}
    original = db.execute

    def query(sql, args):
        if "SELECT FROM stocker_sim.opening_actions" in sql:
            return SimpleNamespace(fetchone=lambda: None)
        if "closing_equity" in sql:
            deferred = plans[int(args[0]) + 1].get("deferred", [])
            return SimpleNamespace(fetchone=lambda: (dict(deferred=deferred), Decimal(1000)))
        return original(sql, args)

    def read(db, day, key, digest, frozen):
        return ([orders[key]], [dict(status="reconciled")]) if key in orders else ([], [])

    db.execute = query
    monkeypatch.setattr(waiting.v3_batch, "_read", read)
    verify = Mock(return_value=Decimal("1200"))
    monkeypatch.setattr(waiting.rc1_integrity, "verify_current", verify)
    return db, plans, item, orders, verify


@pytest.mark.parametrize("cancel", [False, True])
def test_cleared_wait_allows_defense_using_only_the_paper_inventory(monkeypatch, cancel):
    db, _, _, _, verify = delay(monkeypatch, cancel=cancel)
    proposal = preview(db)
    sale, bill = proposal["legs"]
    assert (sale["symbol"], sale["shares"], sale["retain"]) == ("A", "16", "0")
    assert (bill["symbol"], bill["notional"]) == ("BIL", "2000")
    verify.assert_called_once_with(db, UUID(int=20), publication=("2", CLOSE))


@pytest.mark.parametrize("fault", ["slot", "issuer", "limit", "unknown", "absent", "over", "again",
                                   "outstanding", "unverified", "mismatch"])
def test_wait_proof_must_cover_the_whole_delay(monkeypatch, fault):
    db, plans, item, orders, verify = delay(monkeypatch)
    if fault == "slot":
        item["slot"] += 1
    elif fault == "issuer":
        plans[1]["shadow_book"]["holdings"][-1]["issuer_id"] = "unrelated"
    elif fault == "limit":
        item["notional"] = "49"
    elif fault == "unknown":
        monkeypatch.setattr(waiting.v3_batch, "_read", lambda *a: ([orders["1"]], [dict(status="unknown")]))
    elif fault == "absent":
        orders.clear()
    elif fault == "over":
        orders["1"]["notional"] = "51"
    elif fault == "again":
        orders["0"] = orders["1"]
    elif fault == "outstanding":
        plans[2]["deferred"] = [item]
    elif fault == "unverified":
        verify.return_value = None
    else:
        verify.side_effect = PlanningRefused("RC1_RESTART_CONFLICT", "Cash discrepancy")
    with pytest.raises(PlanningRefused):
        preview(db)


def test_wait_can_continue_at_the_same_limit_or_end_on_exit(monkeypatch):
    db, plans, item, orders, _ = delay(monkeypatch)
    orders.clear()
    plans[2]["deferred"] = [item.copy()]
    args = db, CLOSE, "1", "d", plans[1], plans[2]
    waiting.transition(*args)
    plans[2]["deferred"][0]["notional"] = "49"
    with pytest.raises(PlanningRefused):
        waiting.transition(*args)
    del plans[2]["deferred"]
    plans[1]["shadow_book"]["holdings"][-1]["exit_reason"] = "stop"
    with pytest.raises(PlanningRefused):
        waiting.transition(*args)
    plans[2]["shadow_book"]["holdings"].pop()
    waiting.transition(*args)
