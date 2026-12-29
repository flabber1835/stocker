"""Simulated Aegis Max acknowledgements, recovery and broker identities."""

from dataclasses import replace
from decimal import Decimal
import json
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import aegis_paper as engine, execution, paper_open, paper_orders, rc1_reconcile, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_aegis_continuation import _advance, _args, _following, _start
from test_aegis_opening_safety import recurring
from test_rc1_approval import OPEN, journal
from test_rc1_progress import batch
from test_v3_broker import ACCOUNT, DAY, POSITION, client, fixed_clock


def _first(journal, patch, side):
    if side == "buy":
        return journal, *recurring(patch)
    broker, mandate, close = _start(journal, patch)
    close = _following(broker, close, 0.)
    _advance(broker, patch)
    return _args(journal, broker, mandate, close)


def _pending(journal, oid):
    return journal.execute(f"SELECT result FROM {execution.INTENTS} WHERE client_order_id=%s", (oid,)).fetchone()[0]


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("stage", ["submit", "lookup"])
def test_timestamped_partial_is_durable_before_next_read(journal, monkeypatch, side, stage):
    args = _first(journal, monkeypatch, side)
    broker = args[1]
    request = broker.request
    before = len(broker.accepted)
    replies = []
    waits = []
    monkeypatch.setattr(paper_orders, "sleep", waits.append)

    def partial(path, **kwargs):
        row = request(path, **kwargs)
        if not (path.startswith("/v2/orders") and row and len(broker.accepted) == before + 1):
            return row
        replies.append(row["client_order_id"])
        assert row["side"] == side
        if stage == "lookup" and len(replies) == 1:
            return dict(row, status="new", filled_at=None, filled_qty="0", filled_avg_price=None)
        half = Decimal(row["filled_qty"]) / 2
        if len(replies) == (1 if stage == "submit" else 2):
            return dict(row, status="partially_filled", filled_qty=str(half))
        saved = _pending(journal, row["client_order_id"])
        assert saved["status"] == "unknown" and saved["broker_status"] == "partially_filled"
        assert saved["broker_order_id"] == row["id"] and Decimal(saved["filled_shares"]) == half
        assert Decimal(saved["fill_price"]) == Decimal(row["filled_avg_price"]) and "filled_at" not in saved
        return row

    monkeypatch.setattr(broker, "request", partial)
    assert engine.opening(*args)["filled"] == 4
    assert len(set(replies)) == 1 and len(waits) == (1 if stage == "submit" else 2)
    assert engine.recover(*args)["status"] == "verified"
    assert len(broker.accepted) == before + 4


@pytest.mark.parametrize("change", ["order", "quantity", "price"])
def test_partial_survives_interruption_and_repeated_conflicting_replies(journal, monkeypatch, change):
    args = _first(journal, monkeypatch, "buy")
    broker = args[1]
    request = broker.request
    waits = []

    def response(path, **kwargs):
        row = request(path, **kwargs)
        if not row or not path.startswith("/v2/orders"):
            return row
        if path == "/v2/orders":
            return dict(row, status="new", filled_at=None, filled_qty="0", filled_avg_price=None)
        if len(waits) == 1:
            return dict(row, status="partially_filled", filled_qty="1")
        if len(waits) == 2:
            waits.append(0)
            raise InterruptedError
        if change == "order":
            return dict(row, id=str(UUID(int=951)))
        return dict(row, status="partially_filled", filled_at=None,
                    filled_qty="0.5" if change == "quantity" else "1", filled_avg_price="99")

    monkeypatch.setattr(paper_orders, "sleep", waits.append)
    monkeypatch.setattr(broker, "request", response)
    with pytest.raises(InterruptedError):
        engine.opening(*args)
    oid, = broker.accepted
    pending = _pending(journal, oid)
    assert pending["filled_shares"] == "1"
    for _ in range(2):
        report = engine.recover(*args)
        assert report["status"] == "unknown" and report["reason"] == "PAPER_ORDER_EVIDENCE_MISMATCH"
        assert _pending(journal, oid) == pending and list(broker.accepted) == [oid]


@pytest.mark.parametrize("side", ["sell", "buy"])
@pytest.mark.parametrize("fault", ["account_id", "asset_class", "order_id", "time", "full"])
def test_unproven_ack_stops_the_batch(journal, monkeypatch, side, fault):
    args = _first(journal, monkeypatch, side)
    broker = args[1]
    request = broker.request
    before = len(broker.accepted)

    def invalid(path, **kwargs):
        row = request(path, **kwargs)
        if path != "/v2/orders":
            return row
        if fault == "full":
            return dict(row, status="partially_filled")
        if fault == "time":
            return dict(row, status="partially_filled", filled_qty="1", filled_at=f"{broker.session}T08:18:00-05:00")
        return dict(row, **{fault: "crypto" if fault == "asset_class" else str(UUID(int=99999))})

    monkeypatch.setattr(broker, "request", invalid)
    monkeypatch.setattr(paper_orders, "sleep", Mock(side_effect=AssertionError("untrusted acknowledgement")))
    assert engine.opening(*args)["status"] == "unknown"
    assert len(broker.accepted) == before + 1
    assert "broker_order_id" not in _pending(journal, next(reversed(broker.accepted)))


@pytest.mark.parametrize("fault", ["account_id", "asset_class", "client_order_id"])
def test_explicit_fill_scope_is_binding_on_reentry(journal, monkeypatch, fault):
    args = _first(journal, monkeypatch, "buy")
    broker = args[1]
    assert engine.opening(*args)["filled"] == 4
    snapshot = broker.snapshot()
    rows = [json.loads(row.content) for row in snapshot.activity]
    ids = {order["id"]: key for key, order in broker.accepted.items()}
    rows[0].update(asset_class="us_equity", account_id=str(broker.account_id),
                   client_order_id=ids[rows[0]["order_id"]])
    monkeypatch.setattr(v3_broker, "observe", lambda *a, **kw: replace(
        snapshot, activity=v3_broker.capture(broker.session, rows)))
    assert engine.recover(*args)["status"] == "verified"
    rows[0][fault] = "crypto" if fault == "asset_class" else str(UUID(int=99999))
    with pytest.raises(PaperReadBlocked):
        engine.recover(*args)
    assert len(broker.accepted) == 4


@pytest.mark.parametrize("fields", [dict(account_id=str(UUID(int=123))), dict(account_id=None), dict(asset_class="crypto")])
def test_position_scope_before_model_conversion(fixed_clock, fields):
    paper = client(positions=[dict(POSITION, **fields)])
    with pytest.raises(PaperReadBlocked):
        paper.positions()
    with pytest.raises(PaperReadBlocked):
        v3_broker.observe(paper, ACCOUNT, DAY)


def test_quiet_proof_is_required_in_one_receipt_pass(monkeypatch, journal):
    broker, selected, key = batch(monkeypatch, journal, quiet=True)
    snapshot = broker.snapshot()
    assert rc1_reconcile.progress(journal, selected, key, snapshot) == 0
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile.complete(journal, selected, key, snapshot)
    result = paper_open.execute_approved(journal, broker, journal, OPEN, selected, key, planning_dsn="planning")
    assert result["status"] == "no_trade"
    receipts = Mock(wraps=rc1_reconcile._receipts)
    monkeypatch.setattr(rc1_reconcile, "_receipts", receipts)
    assert rc1_reconcile.complete(journal, selected, key, snapshot) == 0
    assert receipts.call_count == 1
    journal.execute(f"UPDATE {execution.PREFLIGHT} SET result='{{}}'")
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile.complete(journal, selected, key, snapshot)
