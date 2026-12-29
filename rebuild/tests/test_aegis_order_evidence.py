"""Max opening and recovery regression cases, using only the repository's offline broker."""

from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
import json

import pytest

from deploy import aegis_paper_host as host
from stocker_batch import aegis_paper as engine, execution, paper_coordination, paper_open
from stocker_batch import rc1_approval, rc1_reconcile, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_aegis_paper import case
from test_rc1_approval import journal


def scenario(monkeypatch, db):
    broker, mandate, close = case(monkeypatch)
    return broker, (db, broker, mandate, lambda _: mandate, close, "planning")


@pytest.mark.parametrize("after,fault", [(1, "quantity"), (3, "missing"), (3, "duplicate"), (3, "identity")])
def test_stop_before_any_further_dispatch(journal, monkeypatch, after, fault):
    broker, args = scenario(monkeypatch, journal)
    original = broker.positions

    def positions():
        rows = original()
        if len(broker.accepted) == after:
            if fault == "quantity":
                rows[0] = rows[0].model_copy(update={"shares": rows[0].shares + 1})
            elif fault == "missing":
                rows.pop(0)
            elif fault == "duplicate":
                rows.append(rows[0])
            else:
                rows[0] = rows[0].model_copy(update={"asset_id": broker.assets["AAA"]})
        return rows

    monkeypatch.setattr(broker, "positions", positions)
    result = engine.opening(*args)
    assert result["reason"] == "RC1_POSITION_DISCREPANCY"
    assert result["filled"] == len(broker.accepted) == after
    assert result["purchases"] == result["proposed"] == 4
    assert result["unknown_orders"] == 0
    assert host._report("open", result)["status"] == "partial"
    assert journal.execute(f"SELECT count(*) FROM {paper_coordination.CLAIMS}").fetchone() == (after,)
    with pytest.raises(PaperReadBlocked, match="AEGIS_OPENING_INCOMPLETE"):
        engine.recover(*args)
    assert len(broker.accepted) == after


@pytest.mark.parametrize("observations", [1, 4])
def test_lagging_balance_holds_without_hiding_the_prefix(journal, monkeypatch, observations):
    from stocker_batch import paper_orders

    monkeypatch.setattr(paper_orders, "sleep", lambda _: None)
    broker, args = scenario(monkeypatch, journal)
    original = broker.account
    lag = [True] * observations

    def account(*a, **kw):
        result = original(*a, **kw)
        if len(broker.accepted) == 1 and lag:
            lag.pop()
            return result.model_copy(update={"cash": Decimal(10000), "buying_power": Decimal(10000)})
        return result

    monkeypatch.setattr(broker, "account", account)
    report = host._report("open", engine.opening(*args))
    assert not lag
    if observations == 1:
        assert report["status"] == "verified" and report["filled"] == len(broker.accepted) == 4
        return
    assert report["status"] == "partial" and report["filled"] == 1 and report["purchases"] == 4
    assert len(broker.accepted) == 1 and broker.cash == Decimal("9813.50")


def test_incomplete_reconciled_result_cannot_authorize_another_leg(journal, monkeypatch):
    broker, args = scenario(monkeypatch, journal)
    execute = paper_open.execute_planned_buy

    def incomplete(*a, **kw):
        result = execute(*a, **kw)
        result.pop("filled_shares")
        return result

    monkeypatch.setattr(paper_open, "execute_planned_buy", incomplete)
    result = engine.opening(*args)
    assert result["status"] == "unknown" and result["reason"] == "PAPER_ORDER_EVIDENCE_MISMATCH"
    assert len(broker.accepted) == 1


def test_verified_recovery_reobserves_positions_and_preserves_attestation(journal, monkeypatch):
    broker, args = scenario(monkeypatch, journal)
    assert engine.opening(*args)["status"] == "verified"
    query = f"SELECT rc1_verified_at FROM {paper_coordination.APPROVALS}"
    stamp, = journal.execute(query).fetchone()
    assert stamp is not None
    broker.held["AAA"] += 1
    with pytest.raises(PaperReadBlocked, match="RC1_FILL_DISCREPANCY"):
        engine.recover(*args)
    assert journal.execute(query).fetchone() == (stamp,)
    broker.held["AAA"] -= 1
    assert engine.recover(*args)["filled"] == 4
    assert journal.execute(query).fetchone() == (stamp,)
    assert len(broker.accepted) == 4


def test_verified_local_replay_rejects_swapped_receipt_identity(journal, monkeypatch):
    broker, args = scenario(monkeypatch, journal)
    assert engine.opening(*args)["status"] == "verified"
    assert journal.execute(f"""
        UPDATE {execution.INTENTS} SET result=jsonb_set(result, ARRAY['asset_id'], to_jsonb(%s::text))
        WHERE security_id='AAA'
    """, (str(broker.assets["DDD"]),)).rowcount == 1
    for action in (engine.opening, engine.recover):
        with pytest.raises(PaperReadBlocked):
            action(*args)
    assert len(broker.accepted) == 4


@pytest.mark.parametrize("fault", ["none", "claim", "mismatch", "missing"])
def test_hold_observes_original_unknown_only_without_writes(journal, monkeypatch, fault):
    broker, args = scenario(monkeypatch, journal)
    broker.interrupt = 1
    with pytest.raises(SystemExit):
        engine.opening(*args)
    oid, = broker.accepted
    if fault == "claim":
        journal.execute(f"DELETE FROM {paper_coordination.CLAIMS}")
    if fault == "mismatch":
        broker.accepted[oid]["symbol"] = "AAA"
    if fault == "missing":
        broker.accepted.clear()
    query = f"SELECT result FROM {execution.INTENTS}"
    before = journal.execute(query).fetchone()
    if fault in ("none", "missing"):
        report = host._report("recover", engine.recover(*args, held=True))
        assert report["status"] == "unknown" and report["unknown_orders"] == 1 and report["filled"] == 0
        if fault == "none":
            assert report["broker_status"] == "filled" and broker.lookups == [oid]
        else:
            assert report["reason"] == "PAPER_ORDER_NOT_FOUND"
    else:
        with pytest.raises(PaperReadBlocked):
            engine.recover(*args, held=True)
        if fault == "claim":
            with pytest.raises(PaperReadBlocked):
                engine.recover(*args)
            assert not broker.lookups
    assert journal.execute(query).fetchone() == before
    assert rc1_approval.pending(journal) == [broker.session]
    assert len(broker.accepted) == (0 if fault == "missing" else 1)


def test_recovery_preserves_original_six_places(journal, monkeypatch):
    broker, args = scenario(monkeypatch, journal)
    broker.interrupt = 1
    with pytest.raises(SystemExit):
        engine.opening(*args)
    order, = broker.accepted.values()
    order["filled_avg_price"] = "100.000000"
    assert engine.recover(*args)["status"] == "reconciled"
    row, = journal.execute(f"SELECT result FROM {execution.INTENTS}").fetchone()
    assert row["average_wire"] == "100.000000" and row["fill_price"] == "100"
    assert len(broker.accepted) == 1


def test_documented_seven_fill_average_is_supported_only_at_explicit_precision():
    # Aggregate evidence from docs/nov30-fill-integrity.md. The complete path
    # separately verifies all native activities and actual positions and cash.
    units, cost = Fraction("27.751147267"), Fraction("1330.95999997998")
    price = Decimal("47.960539")
    assert not rc1_reconcile._mean_matches(units, cost, price, 7)
    assert rc1_reconcile._formation_average(units, cost, price, "47.960539")
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile._formation_average(units, cost, price, "47.9605390")


@pytest.mark.parametrize("wire,first,price,verified", [
    ("99.999999", "0.00007", "99.99", True),  # exact mean 99.999999624..., truncated
    ("99.999990", "0.0018", "99.99", True),   # explicit trailing zero
    ("99.99999", "0.0018", "99.99", False),   # wire precision unavailable
    ("99.999998", "0.00007", "99.99", False), # outside the microdollar interval
    ("100.000000", "0.00007", "100.01", False),  # activity ceiling is one cent higher
])
def test_formation_average_requires_exact_native_economics(journal, monkeypatch, wire, first, price, verified):
    broker, args = scenario(monkeypatch, journal)
    send, snapshot = broker.request, broker.snapshot

    def request(path, **kwargs):
        result = send(path, **kwargs)
        if path == "/v2/orders" and result["symbol"] == "DDD":
            result["filled_avg_price"] = wire
        return result

    def observe():
        current = snapshot()
        if not current.activity:
            return current
        row, *others = [json.loads(item.content) for item in current.activity]
        native = [dict(row, qty=first, price=price),
                  dict(row, id="other", price="100", qty=str(Decimal(row["qty"]) - Decimal(first)))]
        return replace(current, activity=v3_broker.capture(broker.session, native + others))

    monkeypatch.setattr(broker, "request", request)
    monkeypatch.setattr(broker, "snapshot", observe)
    result = engine.opening(*args)
    assert result["status"] == ("verified" if verified else "unknown")
    assert len(broker.accepted) == 4
    if verified:
        assert engine.recover(*args)["status"] == "verified"
        broker.cash += Decimal("0.01")
        with pytest.raises(PaperReadBlocked):
            engine.recover(*args)
