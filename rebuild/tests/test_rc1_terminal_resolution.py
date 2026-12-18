"""Supervised statement review never repairs a broker order or its claim."""

from decimal import Decimal

import pytest

from stocker_batch import execution, paper_coordination as coord, rc1_approval, rc1_operations
from stocker_batch import rc1_resolution, rc1_supervised
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_paper_state import planning, snapshot_reader
from test_rc1_reviewed_resolution import review
from test_rc1_supervised import setup


@pytest.mark.parametrize("sell", [True, False])
@pytest.mark.parametrize("status,quantity", [("expired", 1), ("canceled", 1), ("rejected", 0), ("canceled", 0)])
def test_terminal_shortfall_requires_exact_history(journal, planning, monkeypatch, disposable_database,
                                                   sell, status, quantity):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 1 if sell else 2
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    oid = list(client.accepted)[-1]
    raw = client.accepted[oid]
    raw.update(status=status, filled_qty=str(quantity), filled_at=None, filled_avg_price="100" if quantity else None)
    client.cash = Decimal(400 + 100 * quantity if sell else 1120 - 100 * quantity)
    client.held = {"A": Decimal(16 - quantity if sell else "8.8")}
    if quantity and not sell:
        client.held["BIL"] = Decimal(quantity)
    fields = dict(terminal_id=oid, unattempted=["BIL"] if sell else [])
    with monkeypatch.context() as unseen:
        _, unresolved = review(unseen, journal, client, digest)
        with pytest.raises(PaperReadBlocked):
            unresolved(**fields)
    outcome = rc1_supervised.run(journal, client, "recover", OPEN, digest)
    assert outcome["status"] == ("partial" if quantity else "blocked")
    key = outcome["plan_approval_id"]
    selected = rc1_approval.load(journal, client.account_id, OPEN, key)
    with pytest.raises(PaperReadBlocked):
        rc1_resolution.closing(journal, selected, key)
    with pytest.raises(PaperReadBlocked):
        rc1_approval._journal(journal, client.account_id)
    rows, resolve = review(monkeypatch, journal, client, digest)
    activity = dict(id="final", activity_type="FILL", order_id=raw["id"], symbol=raw["symbol"], side=raw["side"],
                    transaction_time=client.timestamp, qty="1", price="100")
    if not quantity:
        rows.append(activity)
    with pytest.raises(PaperReadBlocked):
        resolve(**fields)
    if quantity:
        rows.append(activity)
    else:
        rows.pop()
    for invalid in (dict(terminal_id="wrong"), dict(unsent_id=oid), dict(cash="10"), dict(positions=[])):
        with pytest.raises(PaperReadBlocked):
            resolve(**(fields | invalid))
    for change in (dict(status="new"), dict(filled_qty="2"), dict(replaced_by="new"), dict(symbol="Q"),
                   dict(qty="1") if sell else dict(notional="10")):
        with monkeypatch.context() as mismatch:
            mismatch.setitem(client.accepted, oid, raw | change)
            with pytest.raises(PaperReadBlocked):
                resolve(**fields)
    with monkeypatch.context() as missing:
        missing.delitem(client.accepted, oid)
        with pytest.raises(PaperReadBlocked):
            resolve(**fields)
    with journal.transaction(force_rollback=True):
        journal.execute(f"UPDATE {coord.CLAIMS} SET owner='00000000-0000-0000-0000-000000000000' WHERE client_order_id=%s",
                        (oid,))
        with pytest.raises(PaperReadBlocked):
            resolve(**fields)
    with journal.transaction(force_rollback=True), monkeypatch.context() as during:
        original = rc1_resolution.paper_orders.lookup_order

        def changed(*args):
            journal.execute(f"UPDATE {coord.CLAIMS} SET owner=gen_random_uuid() WHERE client_order_id=%s", (oid,))
            return original(*args)

        during.setattr(rc1_resolution.paper_orders, "lookup_order", changed)
        with pytest.raises(PaperReadBlocked):
            resolve(**fields)
    if not sell:
        with journal.transaction(force_rollback=True):
            journal.execute(f"UPDATE {execution.INTENTS} SET result=result-'cash_before' WHERE client_order_id=%s", (oid,))
            with pytest.raises(PaperReadBlocked):
                resolve(**fields)
    assert rc1_approval.pending(journal) == [OPEN]
    assert resolve(**fields) == dict(status="resolved", filled=int(not sell))
    assert rc1_approval._journal(journal, client.account_id)
    assert rc1_resolution.closing(journal, selected, key) == (client.cash, client.held)
    assert journal.execute(f"SELECT result FROM {execution.INTENTS} WHERE client_order_id=%s", (oid,)).fetchone()[0] == outcome
    page, ok = rc1_operations.render(disposable_database, OPEN)
    assert ok and "REVIEWED TERMINAL" in page
    capture = snapshot_reader(journal, planning, client.account_id)
    assert capture().tables[coord.CLAIMS].rows == len(client.accepted) == client.interrupt
    for damage in (f"DELETE FROM {coord.CLAIMS}",
                   f"UPDATE {coord.CLAIMS} SET owner=gen_random_uuid()",
                   f"UPDATE {coord.APPROVALS} SET rc1_review=rc1_review-'terminal'",
                   f"UPDATE {execution.INTENTS} SET result=result-'broker_order_id'"):
        with journal.transaction(force_rollback=True):
            journal.execute(damage)
            with pytest.raises(PaperReadBlocked):
                rc1_approval._journal(journal, client.account_id)
            with pytest.raises(ValueError):
                capture()


@pytest.mark.parametrize("quiet", [True, False])
def test_verified_closing_inventory_requires_the_original_receipts(journal, monkeypatch, quiet):
    client, digest = setup(monkeypatch, journal, quiet=quiet)
    assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "verified"
    key = coord.find_session_approval(journal, client.account_id, OPEN).approval_id
    selected = rc1_approval.load(journal, client.account_id, OPEN, key)
    assert rc1_resolution.closing(journal, selected, key) == (client.cash, client.held)
    journal.execute(f"DELETE FROM {execution.PREFLIGHT if quiet else coord.CLAIMS}")
    with pytest.raises(PaperReadBlocked):
        rc1_resolution.closing(journal, selected, key)
