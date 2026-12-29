"""Offline verification of synthetic receipts. No submission or broker access."""

from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import aegis_evidence as proof, paper_buy, paper_morning, paper_sell, postgres, rc1_reconcile
from stocker_batch.alpaca_paper import PaperReadBlocked

DAY = "2026-12-29"


def stamp(clock):
    return f"{DAY}T{clock}+00:00"


@pytest.fixture
def group(monkeypatch):
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat("2026-12-30T15:00:00+00:00"))
    rows = [dict(target_session=DAY, plan_request_id="offline", plan_approval_id="review",
                 client_order_id=f"order-{i}", security_id=f"Q{i}", asset_id=str(UUID(int=i + 1)),
                 starting_shares="0", approved_notional="11", notional="10") for i in range(20)]
    permit = proof.permit(rows[2:])
    expected = sha256(postgres.canonical_json(permit)).hexdigest()
    assert len(set(permit["intents"])) == 18 and expected != proof._PERMIT
    for i, row in enumerate(rows):
        row["intent_at"] = stamp("14:34:00" if i < 2 else "15:20:00")
        if i >= 2:
            row["max_completion"] = dict(permit, start=stamp("15:15:00"))
    assert not proof.valid_intent(rows[-1])
    monkeypatch.setattr(proof, "_PERMIT", expected)
    return rows


def test_replay_requires_exact_approved_suffix(group):
    proposal = dict(aegis_paper="formation/1", aegis_series="recurring")
    sequence = [r["security_id"] for r in group]

    def valid(rows, plan=proposal):
        return proof.valid_sequence(plan, sequence, {r["security_id"]: r for r in rows})

    for n in range(2, 21):
        assert valid(group[:n])
    assert not valid(group, dict(proposal, aegis_paper="continuation/1"))
    assert not valid(group, {})
    assert not valid(group[:4] + group[5:])
    for i in (0, 1, 2, -1):
        bad = deepcopy(group)
        if i in (0, 1):
            bad[i]["max_completion"] = group[-1]["max_completion"]
        else:
            del bad[i]["max_completion"]
        assert not valid(bad)
    group[-1]["max_completion"]["start"] = stamp("15:16:00")
    assert proof.valid_intent(group[-1]) and not valid(group)


def test_changed_proof_or_purchase_identity_rejected(group):
    row = group[2]
    assert proof.valid_intent(row)
    for field in row.keys() - {"intent_at", "max_completion"}:
        assert not proof.valid_intent(dict(row, **{field: "changed"}))
    assert not proof.valid_intent(dict(row, shares="1"))
    for field in (*row["max_completion"], "extra"):
        assert not proof.valid_intent(dict(row, max_completion=dict(row["max_completion"], **{field: "changed"})))
    for bad in (None, [], "", 1, {}):
        assert not proof.valid_intent(dict(row, max_completion=bad))


@pytest.mark.parametrize("start,claim,valid", [
    ("15:14:59", "15:20:00", False), ("15:15:00", "15:16:59", False),
    ("15:15:00", "15:17:00", True), ("15:15:00", "15:29:59", True),
    ("15:15:00", "15:30:00", False), ("15:15:00", "14:34:00", False),
    ("20:15:00", "20:29:59", True), ("20:15:00", "20:30:00", False),
    ("20:15:01", "20:25:00", False),
])
def test_one_window_exclusive_end(group, start, claim, valid):
    row = group[-1]
    row["max_completion"]["start"] = stamp(start)
    row["intent_at"] = stamp(claim)
    assert proof.valid_intent(row) is valid


def test_fill_timing_and_durable_evidence(group, monkeypatch):
    pending = dict(group[2], cash_before="500", status="unknown", reason="RECONCILIATION_REQUIRED")
    leg = dict(symbol=pending["security_id"], asset_id=pending["asset_id"], notional="10",
               approved_notional="11", starting_shares="0", group_limit="500")
    wire = dict(id=str(UUID(int=400)), client_order_id=pending["client_order_id"], symbol=leg["symbol"],
                asset_id=leg["asset_id"], type="market", time_in_force="day", side="buy", notional="10",
                status="filled", filled_qty="1", filled_avg_price="10", filled_at=stamp("15:32:00"),
                created_at=stamp("15:19:58"), submitted_at=stamp("15:20:00"))
    db = Mock()
    db.execute.return_value.fetchall.return_value = []
    monkeypatch.setattr(paper_buy, "finish", lambda db, row: json.loads(postgres.canonical_json(row)))

    def reconcile(record, payload=wire):
        return paper_buy.reconcile(db, record, payload, fractional_client=object(), formation=True)

    saved = reconcile(pending)
    assert saved["status"] == "reconciled" and saved["max_completion"] == pending["max_completion"]
    rows = [dict(transaction_time=stamp("15:32:00"), symbol=leg["symbol"], qty="1", price="10", side="buy")]
    assert rc1_reconcile._match(leg, saved, rows, {}, formation=True) == -10
    assert paper_sell.reconcile(db, None, pending, wire, max_sale=True)["status"] == "unknown"
    assert paper_buy.reconcile(db, pending, wire)["status"] == "unknown"
    assert reconcile(pending, dict(wire, created_at=stamp("15:19:57")))["status"] == "unknown"
    assert reconcile(pending, dict(wire, filled_at=stamp("21:00:00")))["status"] == "unknown"
    missing = pending.copy()
    del missing["max_completion"]
    assert reconcile(missing)["status"] == "unknown"
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile._match(leg, dict(saved, max_completion={}), rows, {}, formation=True)
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile._match(leg, saved, [dict(rows[0], transaction_time=stamp("15:31:57"))], {}, formation=True)
