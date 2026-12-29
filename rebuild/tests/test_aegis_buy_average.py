"""Independent component, principal and replay checks for full Max PAPER buys."""
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal as D
from fractions import Fraction
import json
from math import ceil
from uuid import UUID

import pytest

from stocker_batch import aegis_paper, execution, paper_morning, rc1_fractional_history, rc1_posted
from stocker_batch import rc1_reconcile, rc1_resolution, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_aegis_continuation import _args, _latest
from test_aegis_paper import case
from test_rc1_approval import journal


PARTS = (("59", "42.98"), ("22", "42.98"), ("1.402606469", "42.97"), ("21", "42.97"))
UNITS = "103.402606469"
WIRE = "42.977834"


@pytest.fixture
def evidence(monkeypatch):
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime(2026, 12, 29, 17, tzinfo=timezone.utc))
    leg = dict(symbol="AAA", asset_id=str(UUID(int=912)), starting_shares="0", notional="4444.03",
               approved_notional="4445.03", group_limit="86120.29")
    receipt = dict(leg, status="reconciled", broker_status="filled", cash_before="86131.4",
                   target_session="2026-12-29", intent_at="2026-12-29T14:32:00+00:00",
                   filled_at="2026-12-29T14:32:01+00:00", filled_shares=UNITS, fill_price=WIRE, average_wire=WIRE)
    rows = [dict(symbol=leg["symbol"], side="buy", asset_id=leg["asset_id"], qty=q, price=p,
                 transaction_time=receipt["filled_at"]) for q, p in PARTS]
    return leg, receipt, rows


def test_four_native_components_do_not_release_funding(evidence):
    leg, receipt, rows = evidence
    native = sum(Fraction(t["qty"]) * Fraction(t["price"]) for t in rows)
    reported = Fraction(UNITS) * Fraction(WIRE)
    assert native == Fraction("4444.01999997293") and reported == Fraction("4444.020055992008146")
    assert (ceil(100 * native), ceil(100 * reported)) == (444402, 444403)
    assert round(native, 2) == round(reported, 2) == Fraction("4444.02")
    holdings = {}
    assert rc1_reconcile._match(leg, receipt, rows[::-1], holdings, formation=True) == D("-4444.02")
    assert holdings == {"AAA": D(UNITS)}
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile._match(leg, receipt, rows, {})


@pytest.mark.parametrize("fault", [
    "no_wire", "short_wire", "inconsistent_wire", "outside", "lower_ceiling", "wrong_cent", "clipped",
    "missing_budget", "headroom", "partial", "single", "quantity", "asset", "time", "side", "above_principal",
])
def test_near_average_is_not_sufficient(evidence, fault):
    leg, receipt, rows = evidence
    if fault == "no_wire":
        del receipt["average_wire"]
    elif fault == "short_wire":
        receipt["average_wire"] = "42.97783"
    elif fault == "inconsistent_wire":
        receipt["average_wire"] = "42.977833"
    elif fault == "outside":
        receipt["average_wire"] = receipt["fill_price"] = "42.977835"
    elif fault == "lower_ceiling":
        # A lower wire ceiling would understate the native gross.
        receipt["average_wire"] = receipt["fill_price"] = "42.977833"
        rows[2]["price"] = "42.970001"
    elif fault == "wrong_cent":
        rows[2]["price"] = "42.96"
    elif fault == "clipped":
        receipt["approved_notional"] = leg["approved_notional"] = "4545.03"
    elif fault == "missing_budget":
        del leg["approved_notional"]
    elif fault == "headroom":
        leg["group_limit"] = "4445.029999"
    elif fault == "partial":
        receipt.update(status="partial", broker_status="expired", reason="PAPER_ORDER_EXPIRED")
        del receipt["filled_at"]
    elif fault == "single":
        rows = [dict(rows[0], qty=UNITS, price="42.977833458243")]
    elif fault == "quantity":
        rows[2]["qty"] = "1.402606468"
    elif fault == "asset":
        rows[1]["asset_id"] = str(UUID(int=913))
    elif fault == "time":
        rows[0]["transaction_time"] = "2026-12-29T14:31:54+00:00"
    elif fault == "side":
        rows[0]["side"] = "sell"
    elif fault == "above_principal":
        receipt["notional"] = leg["notional"] = "4444.02"
        receipt["approved_notional"] = leg["approved_notional"] = "4445.02"
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile._match(leg, receipt, rows, {}, formation=True)


def test_explicit_trailing_zero_and_equal_ceilings(evidence):
    leg, receipt, rows = evidence
    # The native average is 12.3497994. A normalized price alone cannot
    # identify the precision of the broker response.
    receipt["notional"] = leg["notional"] = "617.49"
    receipt["approved_notional"] = leg["approved_notional"] = "618.49"
    receipt.update(average_wire="12.349800", fill_price="12.3498", filled_shares="50")
    rows = [dict(rows[0], qty="1.003", price="12.34"), dict(rows[1], qty="48.997", price="12.35")]
    assert rc1_reconcile._match(leg, receipt, rows, {}, formation=True) == D("-617.49")
    for wire in ("12.34980", "12.3498", "12.3498000"):
        with pytest.raises(PaperReadBlocked):
            rc1_reconcile._match(leg, dict(receipt, average_wire=wire), rows, {}, formation=True)


@pytest.mark.parametrize("interrupt", [None, "submit", "posting"])
def test_verified_debit_in_journal_preserves_principal_and_posted_cash(journal, monkeypatch, interrupt):
    broker, mandate, close = case(monkeypatch, target=.5)
    broker.cash = initial = D("177801.20")
    broker.last_equity = str(initial)
    mandate = replace(mandate, cash=initial, recurring=True, last=mandate.first.replace(month=12))
    args = _args(journal, broker, mandate, close)
    send, snapshot = broker.request, broker.snapshot
    altered = []

    def request(path, **kwargs):
        result = send(path, **kwargs)
        if path == "/v2/orders" and len(broker.accepted) == 1:
            assert D(result["notional"]) == D("4444.03")
            result.update(filled_qty=UNITS, filled_avg_price=WIRE)
            broker.held[result["symbol"]] = D(UNITS)
            broker.cash += D(".01")
            if interrupt == "submit":
                raise InterruptedError
        return result

    def observe():
        current = snapshot()
        if not current.activity:
            return current
        first, *others = [json.loads(item.content) for item in current.activity]
        native = [dict(first, id=f"component-{i}", qty=q, price=p) for i, (q, p) in enumerate(PARTS)]
        if altered:
            native[-1]["order_id"] = str(UUID(int=500))
        return replace(current, activity=v3_broker.capture(broker.session, native + others))

    monkeypatch.setattr(broker, "request", request)
    monkeypatch.setattr(broker, "snapshot", observe)
    if interrupt:
        if interrupt == "posting":
            from stocker_batch import rc1_fractional_power

            def stop(*_):
                raise InterruptedError

            with monkeypatch.context() as during:
                during.setattr(rc1_fractional_power, "wait_for_posting", stop)
                with pytest.raises(InterruptedError):
                    aegis_paper.opening(*args)
            (saved,), = journal.execute(f"SELECT result FROM {execution.INTENTS}").fetchall()
            wire, = broker.accepted.values()
            assert saved["status"] == "unknown" and saved["broker_status"] == "filled"
            assert saved["broker_order_id"] == wire["id"] and saved["filled_shares"] == UNITS
            wire["id"] = str(UUID(int=123456))
            changed = aegis_paper.recover(*args)
            assert changed["status"] == "unknown" and changed["reason"] == "PAPER_ORDER_EVIDENCE_MISMATCH"
            wire["id"] = saved["broker_order_id"]
        else:
            with pytest.raises(InterruptedError):
                aegis_paper.opening(*args)
        result = aegis_paper.recover(*args)
        assert result["status"] == "reconciled" and len(broker.accepted) == 1
    else:
        assert aegis_paper.opening(*args)["status"] == "verified"
        assert aegis_paper.recover(*args)["filled"] == len(broker.accepted) == 4
    selected, key = _latest(journal, broker)
    receipts = dict(journal.execute(f"SELECT security_id, result FROM {execution.INTENTS}"))
    proof = rc1_posted._prior(journal, selected)
    buys = proof["purchases"]
    first = receipts[buys[0]["symbol"]]
    assert first["average_wire"] == first["fill_price"] == WIRE and first["status"] == "reconciled"
    terms = rc1_posted._terms({p["symbol"]: dict(notional=p["approved_notional"]) for p in buys},
                               proof, receipts, None)
    next_leg = terms[buys[1]["symbol"]]
    assert D(next_leg["cash_before"]) == initial - D("4444.02")
    assert D(next_leg["group_limit"]) == initial - D("4445.03")
    if not interrupt:
        assert rc1_resolution.closing(journal, selected, key) == (broker.cash, broker.held)
        assert rc1_fractional_history.verified(journal, selected, key) is None
        broker.cash += D(".01")
        with pytest.raises(PaperReadBlocked):
            aegis_paper.recover(*args)
        broker.cash -= D(".01")
        altered.append(True)
        with pytest.raises(PaperReadBlocked):
            aegis_paper.recover(*args)
        assert len(broker.accepted) == 4
