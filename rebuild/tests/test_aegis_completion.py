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
    monkeypatch.setattr(proof, "_PERMIT", expected)
    monkeypatch.setitem(proof._LIMITS2, "prior_permit", expected)
    second = proof.permit2(rows[12:])
    indices = tuple(i for i, value in enumerate(permit["intents"]) if value in second["intents"])
    assert len(indices) == 8 and second["prior_start"] == stamp("15:50:30.865429")
    for i, row in enumerate(rows):
        row["intent_at"] = stamp("14:34:00" if i < 2 else "15:55:00" if i < 12 else "16:11:00")
        if 2 <= i < 12:
            row["max_completion"] = dict(permit, start=second["prior_start"])
        elif i >= 12:
            row["max_completion"] = dict(second, start=stamp("16:06:00"))
    assert not proof.valid_intent(rows[2]) and not proof.valid_intent(rows[-1])
    monkeypatch.setattr(proof, "_SUFFIX", indices)
    monkeypatch.setattr(proof, "_PERMIT2", sha256(postgres.canonical_json(second)).hexdigest())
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
    for i in (0, 1, 2, 11, 12, -1):
        bad = deepcopy(group)
        if i in (0, 1):
            bad[i]["max_completion"] = group[-1]["max_completion"]
        else:
            del bad[i]["max_completion"]
        assert not valid(bad)
    # Both rows individually validate, but their groups cannot be interchanged.
    swapped = group.copy()
    swapped[11], swapped[12] = swapped[12], swapped[11]
    assert not proof.valid_sequence(proposal, [r["security_id"] for r in swapped],
                                    {r["security_id"]: r for r in swapped})
    group[-1]["max_completion"]["start"] = stamp("16:07:00")
    assert proof.valid_intent(group[-1]) and not valid(group)


def test_no_marker_crossover_even_with_matching_timestamp(group, monkeypatch):
    first, second = group[11], group[12]
    for row, other in ((first, second), (second, first)):
        assert proof.valid_intent(row)
        assert not proof.valid_intent(dict(row, max_completion=other["max_completion"],
                                           intent_at=other["intent_at"]))
    assert not proof.valid_intent(dict(first, max_completion=dict(first["max_completion"],
                                                                 start=stamp("15:50:31"))))
    for bad in (group[13:], group[11:], group[12:19] + [group[12]]):
        with pytest.raises(ValueError):
            proof.permit2(bad)
    monkeypatch.setattr(proof, "_SUFFIX", tuple(reversed(proof._SUFFIX)))
    assert not proof.valid_intent(first)


@pytest.mark.parametrize("index", [2, 12])
def test_changed_proof_or_purchase_identity_rejected(group, index):
    row = group[index]
    assert proof.valid_intent(row)
    for field in row.keys() - {"intent_at", "max_completion"}:
        assert not proof.valid_intent(dict(row, **{field: "changed"}))
    assert not proof.valid_intent(dict(row, shares="1"))
    for field in (*row["max_completion"], "extra"):
        assert not proof.valid_intent(dict(row, max_completion=dict(row["max_completion"], **{field: "changed"})))
    for bad in (None, [], "", 1, {}):
        assert not proof.valid_intent(dict(row, max_completion=bad))


@pytest.mark.parametrize("start,claim,valid", [
    ("16:05:59", "16:11:00", False), ("16:06:00", "16:07:59", False),
    ("16:06:00", "16:08:00", True), ("16:06:00", "16:20:59", True),
    ("16:06:00", "16:21:00", False), ("16:06:00", "14:34:00", False),
    ("20:15:00", "20:29:59", True), ("20:15:00", "20:30:00", False),
    ("20:15:01", "20:25:00", False),
])
def test_second_window_exclusive_end(group, start, claim, valid):
    row = group[-1]
    row["max_completion"]["start"] = stamp(start)
    row["intent_at"] = stamp(claim)
    assert proof.valid_intent(row) is valid


@pytest.mark.parametrize("claim,valid", [
    ("15:52:30.865428", False), ("15:52:30.865429", True),
    ("16:05:30.865428", True), ("16:05:30.865429", False),
])
def test_original_window_keeps_actual_microseconds(group, claim, valid):
    assert proof.valid_intent(dict(group[11], intent_at=stamp(claim))) is valid


@pytest.mark.parametrize("index,created,early", [(2, "15:54:58", "15:54:57"), (12, "16:10:58", "16:10:57")])
def test_fill_timing_and_durable_evidence(group, monkeypatch, index, created, early):
    pending = dict(group[index], cash_before="500", status="unknown", reason="RECONCILIATION_REQUIRED")
    leg = dict(symbol=pending["security_id"], asset_id=pending["asset_id"], notional="10",
               approved_notional="11", starting_shares="0", group_limit="500")
    wire = dict(id=str(UUID(int=400)), client_order_id=pending["client_order_id"], symbol=leg["symbol"],
                asset_id=leg["asset_id"], type="market", time_in_force="day", side="buy", notional="10",
                status="filled", filled_qty="1", filled_avg_price="10", filled_at=stamp("16:32:00"),
                created_at=stamp(created), submitted_at=pending["intent_at"])
    db = Mock()
    db.execute.return_value.fetchall.return_value = []
    monkeypatch.setattr(paper_buy, "finish", lambda db, row: json.loads(postgres.canonical_json(row)))

    def reconcile(record, payload=wire):
        return paper_buy.reconcile(db, record, payload, fractional_client=object(), formation=True)

    saved = reconcile(pending)
    assert saved["status"] == "reconciled" and saved["max_completion"] == pending["max_completion"]
    rows = [dict(transaction_time=stamp("16:32:00"), symbol=leg["symbol"], qty="1", price="10", side="buy")]
    assert rc1_reconcile._match(leg, saved, rows, {}, formation=True) == -10
    assert paper_sell.reconcile(db, None, pending, wire, max_sale=True)["status"] == "unknown"
    assert paper_buy.reconcile(db, pending, wire)["status"] == "unknown"
    assert reconcile(pending, dict(wire, created_at=stamp(early)))["status"] == "unknown"
    assert reconcile(pending, dict(wire, filled_at=stamp("21:00:00")))["status"] == "unknown"
    missing = pending.copy()
    del missing["max_completion"]
    assert reconcile(missing)["status"] == "unknown"
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile._match(leg, dict(saved, max_completion={}), rows, {}, formation=True)
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile._match(leg, saved, [dict(rows[0], transaction_time=stamp("16:31:57"))], {}, formation=True)
