"""Broker doubles and disposable journals only."""

from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import execution, paper_coordination as coord, paper_orders, rc1_supervised
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_supervised import setup


def saved(db, oid):
    return db.execute(f"""
        SELECT i.result, c.owner FROM {execution.INTENTS} i JOIN {coord.CLAIMS} c USING (client_order_id)
        WHERE i.client_order_id=%s
    """, (oid,)).fetchone()


@pytest.mark.parametrize("side", ["sell", "buy"])
def test_terminal_shortfall_requires_consistent_fill_fields(side):
    pending = dict(client_order_id="first", security_id="A")
    raw = dict(id=UUID(int=1), client_order_id="first", symbol="A", side=side, type="market",
               time_in_force="day", status="canceled", filled_qty="0")
    assert paper_orders.MarketOrder(**raw).matches(pending, side)
    stamp = f"{OPEN}T09:33:00-05:00"
    for change in (dict(canceled_at=stamp, filled_qty="1", filled_avg_price="100"),
                   dict(status="expired", expired_at=stamp, filled_qty="1", filled_avg_price="100"),
                   dict(status="rejected", failed_at=stamp)):
        assert paper_orders.MarketOrder(**(raw | change)).matches(pending, side)
    for change in (dict(filled_avg_price="100"), dict(filled_at=stamp), dict(status="new", filled_at=stamp),
                   dict(canceled_at=stamp, expired_at=stamp), dict(status="new", canceled_at=stamp),
                   dict(status="expired", failed_at=stamp),
                   dict(status="partially_filled", filled_at=stamp, filled_qty="1", filled_avg_price="100"),
                   dict(status="rejected", filled_qty="1", filled_avg_price="100")):
        assert not paper_orders.MarketOrder(**(raw | change)).matches(pending, side)


@pytest.mark.parametrize("side,conflict", [
    ("sell", "replacement"), ("buy", "replacement"), ("sell", "canceled_at"),
    ("buy", "expired_at"), ("sell", "failed_at"), ("sell", "partially_filled"),
])
@pytest.mark.parametrize("poll", [False, True])
def test_contradiction_stops_submission_poll_or_recovery(monkeypatch, journal, side, conflict, poll):
    client, digest = setup(monkeypatch, journal)
    request, waits = client.request, []
    other = str(UUID(int=77))
    if conflict == "replacement":
        invalid = dict(replaced_by=other) if poll else dict(replaces=other)
    elif conflict == "partially_filled":
        invalid = dict(status="partially_filled", filled_at=None)
    else:
        invalid = {conflict: client.timestamp}

    def contradictory(path, *, order=None, allow_missing=False):
        raw = request(path, order=order, allow_missing=allow_missing)
        if path.startswith("/v2/orders") and raw and raw["side"] == side:
            if poll and order:
                return dict(raw, status="accepted", filled_qty="0", filled_avg_price=None, filled_at=None)
            return raw | invalid
        return raw

    with monkeypatch.context() as first:
        first.setattr(client, "request", contradictory)
        first.setattr(paper_orders, "sleep", waits.append)
        client.opening_budget = Mock()
        guarded = paper_orders.GuardedClient(client, lambda: None)
        outcome = rc1_supervised.run(journal, guarded, "open", OPEN, digest, "planning")
    assert outcome["status"] == "unknown" and waits == ([1] if poll else [])
    oid = outcome["client_order_id"]
    assert len(client.accepted) == (1 if side == "sell" else 2)
    assert client.lookups == ([oid] if poll else [])
    pending, owner = saved(journal, oid)
    assert pending["status"] == "unknown" and pending.get("broker_status") == ("accepted" if poll else None)
    raw = client.accepted[oid]
    for change in (invalid, dict(status="new", filled_qty="0", filled_avg_price=None, filled_at=client.timestamp),
                   dict(status="partially_filled", filled_at=client.timestamp),
                   dict(replaces=other), dict(replaced_by=other), dict(replaced_at=client.timestamp),
                   dict(status="replaced"), dict(status="pending_replace"), dict(replaces="")):
        client.accepted[oid] = raw | change
        assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "unknown"
        assert saved(journal, oid) == (pending, owner)
    client.accepted[oid] = dict(raw, replaces=None, replaced_by=None, replaced_at=None,
                                canceled_at=None, expired_at=None, failed_at=None)
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "reconciled"
    assert saved(journal, oid)[1] == owner
    assert len(client.accepted) == (1 if side == "sell" else 2) and set(client.lookups) == {oid}


@pytest.mark.parametrize("status,qty", [("rejected", "0"), ("canceled", "0"), ("expired", "1"),
                                       ("canceled", "1"), ("filled", "7.2")])
def test_unconfirmed_position_does_not_reopen_a_terminal_sale(monkeypatch, journal, status, qty):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 1
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    (oid, full), = client.accepted.items()
    terminal = dict(full, status=status, filled_qty=qty, filled_avg_price="100" if qty != "0" else None,
                    filled_at=client.timestamp if status == "filled" else None)
    client.accepted[oid] = terminal
    with monkeypatch.context() as unavailable:
        unavailable.setattr(client, "positions", Mock(side_effect=PaperReadBlocked("PAPER_BROKER_UNAVAILABLE")))
        assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "unknown"
    pending, owner = saved(journal, oid)
    assert pending["broker_status"] == status and pending["status"] == "unknown"
    conflicts = [dict(status="new"), dict(status="expired" if status == "canceled" else "canceled"),
                 dict(filled_avg_price="101"), dict(filled_at=f"{OPEN}T09:33:00-05:00")]
    if status != "filled":
        conflicts.extend([full, dict(filled_qty="2", filled_avg_price="100")])
    with monkeypatch.context() as conflict:
        conflict.setattr(client, "positions", Mock(side_effect=AssertionError("conflicting order")))
        for change in conflicts:
            client.accepted[oid] = terminal | change
            result = rc1_supervised.run(journal, client, "recover", OPEN, digest)
            assert result == dict(pending, reason="PAPER_ORDER_EVIDENCE_MISMATCH")
            assert saved(journal, oid) == (pending, owner)
    client.accepted[oid] = terminal
    client.held["A"] = Decimal(16) - Decimal(qty)
    result = rc1_supervised.run(journal, client, "recover", OPEN, digest)
    assert result["status"] == {"0": "blocked", "1": "partial", "7.2": "reconciled"}[qty]
    assert saved(journal, oid) == (result, owner) and list(client.accepted) == [oid]
