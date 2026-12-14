from datetime import date
from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.v3_broker import Snapshot, capture
from stocker_batch.v3_statement import Entitlement, Link, Statement, reconcile

A = UUID(int=11)
DAY = date(2026, 12, 14)
NEXT = date(2026, 12, 15)
START = Statement(account=A, session="2026-12-11", cash="100")
DIV = Entitlement(account=A, action=UUID(int=71), symbol="XY", kind="dividend", gross="20", payable=str(DAY))
PAID = Link(claim=DIV, identifier="paid", reference="reviewed", code="DIV", amount="20")
TAX = Link(claim=DIV, identifier="tax", reference="reviewed", code="DIVFT", amount="-3")


def snapshot(session, cash, links, **changes):
    rows = [dict(id=a.identifier, activity_type=a.code, date=str(session), net_amount=str(a.amount),
                 symbol=a.claim.symbol, status="executed", currency="USD") | changes for a in links]
    return Snapshot(A, session, D(cash), (), capture(session, rows))


def test_actual_activity_and_cash_must_agree_with_independent_review():
    links = (TAX, PAID)
    observed = snapshot(DAY, "117", links)
    new = reconcile(START, observed, links, {}, {})
    assert new.cash == 117 and START.cash == 100
    assert reconcile(START, observed, links, {}, {}) == new
    assert reconcile(START, snapshot(DAY, "100", ()), (), {}, {}).cash == 100
    for wrong in (dict(currency="CAD"), dict(symbol="REUSED"), dict(status="pending"), dict(net_amount="0")):
        with pytest.raises(PaperReadBlocked):
            reconcile(START, snapshot(DAY, "117", links, **wrong), links, {}, {})
    for explained in ((PAID,), (TAX,), (PAID, PAID), ()):
        with pytest.raises(PaperReadBlocked):
            reconcile(START, observed, explained, {}, {})
    with pytest.raises(PaperReadBlocked):
        reconcile(START, snapshot(DAY, "117.01", links), links, {}, {})


def test_reversal_and_replacement_use_the_original_receipt_once():
    paid = reconcile(START, snapshot(DAY, "117", (PAID, TAX)), (PAID, TAX), {}, {})
    saved = Statement.model_validate_json(paid.model_dump_json())
    reverse = TAX.model_copy(update=dict(identifier="reverse", amount=D("3"), reverses="tax"))
    correct = TAX.model_copy(update=dict(identifier="correct", amount=D("-2")))
    links = (correct, reverse)
    result = reconcile(saved, snapshot(NEXT, "118", links), links, {}, {})
    assert result.cash == 118 and result.seen == {"correct", "tax", "reverse", "paid"}
    assert reconcile(saved, snapshot(NEXT, "118", links), links, {}, {}) == result
    for bad in (TAX, correct, reverse.model_copy(update={"reverses": "paid"}),
                reverse.model_copy(update={"amount": D("2")}),
                PAID.model_copy(update=dict(identifier="again")),
                PAID.model_copy(update=dict(identifier="void", amount=D("-20"), reverses="paid"))):
        with pytest.raises(PaperReadBlocked):
            reconcile(saved, snapshot(NEXT, saved.cash + bad.amount, (bad,)), (bad,), {}, {})


def test_merger_receipt_does_not_require_current_ownership():
    merger = DIV.model_copy(update={"kind": "merger"})
    link = PAID.model_copy(update={"claim": merger, "code": "MA"})
    observed = snapshot(DAY, "120", (link,))
    assert reconcile(START, observed, (link,), {}, {}).cash == 120
    for change in (dict(payable=NEXT), dict(account=UUID(int=6)), dict(gross=D(19)), dict(kind="dividend")):
        bad = link.model_copy(update={"claim": merger.model_copy(update=change)})
        with pytest.raises(PaperReadBlocked):
            reconcile(START, observed, (bad,), {}, {})
