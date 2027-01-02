"""An unchanged net amount cannot replace the original confirmed sales."""
from decimal import Decimal
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from aegis_ira import execution as ex
from test_ira_roundtrip import READ, READ_COST
from test_ira_stock_return import account, returning


FAULTS = ("broker", "same-net", "missing", "proof", "sell-requests", "buy-requests",
          "receipt-broker", "receipt-missing", "issued")


def _damage(r, fault):
    if fault in ("missing", "proof"):
        change = ("DELETE FROM roth_execution.confirmed" if fault == "missing" else
                  "UPDATE roth_execution.confirmed SET proof=repeat('a',64)")
        assert r.db.execute(change + " WHERE opening=%s AND stage='rotation'", (r.plan.opening,)).rowcount == 1
        return
    (sequence, event), (prior, sale_stage) = r.db.execute("""
        SELECT sequence,event FROM roth_execution.history WHERE event->>'kind'='stage'
        ORDER BY sequence DESC LIMIT 2
    """).fetchall()
    assert event["plan"] == sale_stage["plan"] and event["requests"][0] == r.command.request
    sale = event["evidence"]["sales"][0]
    if fault.startswith("receipt-"):
        sequence, event = r.db.execute("""
            SELECT sequence,event FROM roth_execution.history WHERE sequence > %s AND sequence < %s
            ORDER BY sequence LIMIT 1
        """, (prior, sequence)).fetchone()
        assert event["kind"] == "receipt" and event["request"] == sale_stage["requests"][0]
        if fault == "receipt-missing":
            assert r.db.execute("DELETE FROM roth_execution.history WHERE sequence=%s", (sequence,)).rowcount == 1
            return
        event["broker"] = str(UUID(int=1))
    elif fault == "issued":
        assert r.db.execute("""
            UPDATE roth_execution.intents SET issued=issued - interval '1 microsecond' WHERE request=%s
        """, (sale_stage["requests"][0],)).rowcount == 1
        return
    elif fault == "sell-requests":
        sequence, event = prior, sale_stage
        event["requests"][0] = r.command.request
    elif fault == "buy-requests":
        event["requests"][0] = sale_stage["requests"][0]
    elif fault == "broker":
        sale["broker"] = str(UUID(int=1))
    else:
        assert fault == "same-net"
        for field in ("gross", "fee"):
            sale[field] = str(Decimal(sale[field]) + Decimal("0.01"))
    assert r.db.execute("UPDATE roth_execution.history SET event=%s WHERE sequence=%s",
                        (Jsonb(event), sequence)).rowcount == 1


def _refuse_changed_sale(r, fault, count):
    sells = r.stage("sell", count)
    buys = r.claim()
    r.command = buys[0]
    assert r.command.side == "buy" and ex.lookup(r.db, r.binding, r.plan) == (*sells, *buys)
    assert ex.capture(r.db, r.binding) and ex.halted(r.db, r.binding) is None
    r.now = r.pacer.reserve(max(r.now, r.earliest - READ), READ_COST + 3, READ) + READ
    before = len(r.calls)
    _damage(r, fault)
    with pytest.raises(ValueError):
        r.step(r.cutoff)
    assert r.calls[before:] == [] and ex.halted(r.db, r.binding) == "stage_integrity"
    assert ex.status(r.db, r.binding, r.command) == "ready"
    with pytest.raises(ValueError):
        ex.lookup(r.db, r.binding, r.plan)
    with pytest.raises(ValueError):
        ex.capture(r.db, r.binding)


@pytest.mark.parametrize("fault", FAULTS)
def test_return_preserves_confirmation_after_claim(returning, fault):
    _refuse_changed_sale(returning, fault, 1)


@pytest.mark.parametrize("fault", FAULTS)
def test_defensive_preserves_confirmation_after_claim(account, fault):
    account.load(0)
    account.stage("buy", 20)
    account.load(1)
    assert account.plan.defensive_bill == "posted-v1"
    _refuse_changed_sale(account, fault, 20)
