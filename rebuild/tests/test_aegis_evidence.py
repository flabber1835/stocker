"""Isolated Aegis Max receipt, clock and activity regressions."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial
import json
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import aegis_evidence, aegis_paper, paper_morning, rc1_approval, rc1_reconcile, v3_broker
from stocker_batch import paper_buy
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_aegis_paper import case
from test_rc1_approval import journal


@pytest.mark.parametrize("fault,limit", [
    ("late", 1), ("early", 1), ("repeated", 2), ("skew", 1), ("close", 1),
    ("offset", 1), ("premature", 1),
    ("created_at", 1), ("submitted_at", 1),
])
def test_reject_before_next_claim(journal, monkeypatch, fault, limit):
    broker, mandate, close = case(monkeypatch)
    request = broker.request

    def changed(path, **kwargs):
        row = request(path, **kwargs)
        n = len(broker.accepted)
        if path == "/v2/orders":
            if fault in ("created_at", "submitted_at"):
                row[fault] = f"{broker.session}T09:36:00-05:00"
            if n == 1 and fault in ("late", "early"):
                hour = "18:59" if fault == "late" else "06:01"
                row["filled_at"] = f"{broker.session}T{hour}:00-05:00"
            if n == 2 and fault == "repeated":
                row["id"] = next(iter(broker.accepted.values()))["id"]
        if path == "/v2/clock" and n == 1:
            if fault == "skew":
                row["timestamp"] = f"{broker.session}T09:36:00-05:00"
            if fault == "offset":
                row["timestamp"] = f"{broker.session}T09:32:03-05:00"
            if fault == "premature":
                row["timestamp"] = f"{broker.session}T09:31:59-05:00"
            if fault == "close":
                row["next_close"] = f"{broker.session}T19:00:00-05:00"
        return row

    monkeypatch.setattr(broker, "request", changed)
    args = journal, broker, mandate, lambda _: mandate, close, "planning"
    result = aegis_paper.opening(*args)
    assert len(broker.accepted) == limit
    assert rc1_approval.pending(journal) == [broker.session]
    if fault in ("late", "early", "repeated", "created_at", "submitted_at"):
        assert result["status"] == "unknown"
        assert aegis_paper.recover(*args)["status"] == "unknown"
    else:
        assert result["status"] == "blocked"
    assert len(broker.accepted) == limit


def test_component_times_at_recovery_and_dispatch_replay(journal, monkeypatch):
    broker, mandate, close = case(monkeypatch)
    args = journal, broker, mandate, lambda _: mandate, close, "planning"
    assert aegis_paper.opening(*args)["status"] == "verified"
    snap = broker.snapshot()
    rows = [json.loads(item.content) for item in snap.activity]
    rows[0]["transaction_time"] = f"{broker.session}T18:59:00-05:00"
    wrong = replace(snap, activity=v3_broker.capture(broker.session, rows))
    monkeypatch.setattr(v3_broker, "observe", lambda *args, **kwargs: wrong)
    for check in (aegis_paper.recover, aegis_paper.opening):
        with pytest.raises(PaperReadBlocked):
            check(*args)
        assert len(broker.accepted) == 4


def test_returning_to_a_verified_opening_rechecks_cash(journal, monkeypatch):
    broker, mandate, close = case(monkeypatch)
    args = journal, broker, mandate, lambda _: mandate, close, "planning"
    assert aegis_paper.opening(*args)["status"] == "verified"
    broker.cash -= Decimal(".01")
    with pytest.raises(PaperReadBlocked):
        aegis_paper.opening(*args)
    assert len(broker.accepted) == 4


def test_multiple_execution_times_and_late_confirmation(monkeypatch):
    day = "2026-12-29"
    last = datetime.fromisoformat(day + "T09:46:00-05:00")
    monkeypatch.setattr(paper_morning, "utcnow", lambda: last + timedelta(minutes=1))

    def rows(*instants):
        return [{"transaction_time": (last + timedelta(seconds=s)).isoformat()} for s in instants]

    times = partial(aegis_evidence.times, day, intent=day + "T09:44:30-05:00")
    assert times(last.isoformat(), rows(1, -60))
    assert not times(last.isoformat(), rows(-3, -60))
    assert not times(last.isoformat(), rows(3, 0))
    assert not times(last.isoformat(), rows(-3600, 0))
    assert not times(last.isoformat(), rows(-94, 0))
    assert not times((last + timedelta(minutes=2)).isoformat())
    assert not times(day + "T09:45:00")
    assert not times(last.isoformat(), wire={"submitted_at": (last + timedelta(seconds=3)).isoformat()})
    assert times(last.isoformat(), wire={"submitted_at": (last - timedelta(seconds=60)).isoformat()})


@pytest.mark.parametrize("terminal", ["canceled", "expired"])
def test_partial_has_no_completed_order_time(monkeypatch, terminal):
    day = "2026-12-29"
    now = datetime.fromisoformat(day + "T09:47:00-05:00")
    monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
    leg = dict(symbol="ABC", asset_id="asset", notional="50", starting_shares="0",
               approved_notional="51", group_limit="100")
    partial = dict(leg, status="partial", broker_status=terminal, reason="PAPER_ORDER_" + terminal.upper(),
                   intent_at=day + "T09:33:00-05:00", target_session=day,
                   filled_shares="1", fill_price="10", cash_before="100")
    trade = dict(symbol="ABC", side="buy", qty="1", price="10", transaction_time=day + "T09:35:00-05:00")
    holdings = {}
    assert rc1_reconcile._match(leg, partial, [trade], holdings, formation=True) == -10
    assert holdings == {"ABC": Decimal(1)}
    trade["transaction_time"] = day + "T18:00:00-05:00"
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile._match(leg, partial, [trade], {}, formation=True)


@pytest.mark.parametrize("terminal", ["canceled", "expired"])
def test_terminal_price_precision_requires_component_evidence(monkeypatch, terminal):
    day = "2026-12-29"
    stamp = day + "T09:36:02-05:00"
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(stamp))
    leg = dict(symbol="ABC", asset_id=str(UUID(int=3)), starting_shares="0", notional="250",
               approved_notional="251", group_limit="500")
    pending = dict(leg, client_order_id="X", plan_request_id="plan", plan_approval_id="approval",
                   intent_at=day + "T09:36:00-05:00", target_session=day, status="unknown",
                   reason="RECONCILIATION_REQUIRED", cash_before="500", security_id="ABC")
    raw = dict(id=str(UUID(int=2)), client_order_id="X", symbol="ABC", asset_id=leg["asset_id"],
               type="market", time_in_force="day", side="buy", notional="250", status=terminal,
               filled_qty="1.865", filled_avg_price="99.999999", filled_at=None)
    db = Mock()
    db.execute.return_value.fetchall.return_value = []
    monkeypatch.setattr(paper_buy, "finish", lambda db, saved: saved)
    saved = paper_buy.reconcile(db, pending, raw, fractional_client=object(), formation=True)
    rows = [dict(transaction_time=stamp, symbol="ABC", qty=q, price=p, side="buy")
            for q, p in [("0.00007", "99.99"), ("1.86493", "100")]]
    assert saved["status"] == "partial" and "filled_at" not in saved
    assert rc1_reconcile._match(leg, saved, rows, {}, formation=True) == Decimal("-186.50")
    rows[0]["price"] = "99"
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile._match(leg, saved, rows, {}, formation=True)
