"""Receipt precision never permits a different quantity or a different cent."""

from decimal import Decimal

import pytest

from stocker_batch import rc1_approval, rc1_reconcile, rc1_resolution, rc1_supervised
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_reviewed_resolution import review
from test_rc1_supervised import setup


def match(average, fills):
    leg = dict(symbol="A", asset_id="asset", shares="3", starting_shares="3", retain="0")
    receipt = dict(shares="3", filled_shares="3", fill_price=average, asset_id="asset", remaining_shares="0")
    rows = [dict(symbol="A", side="sell", qty=quantity, price=price) for quantity, price in fills]
    return rc1_reconcile._match(leg, receipt, rows, {"A": Decimal(3)})


@pytest.mark.parametrize("last,average,credit", [
    ("10.03", "10.01", "30.03"),
    ("10.01", "10.003333", "30.01"),
    ("10.01", "10.003333333", "30.01"),
    ("10.025", "10.008333", "30.02"),
    ("10.035", "10.011667", "30.04"),
])
def test_exact_or_correctly_rounded_repeating_average(last, average, credit):
    assert match(average, [("2", "10"), ("1", last)]) == Decimal(credit)


@pytest.mark.parametrize("average,fills", [
    ("10.003334", [("2", "10"), ("1", "10.01")]),          # last digit
    ("10.00333", [("2", "10"), ("1", "10.01")]),           # insufficient precision
    ("10.003333", [("3", "10.003333333")]),                # one fill
    ("10.000002", [("1.5", "10"), ("1.5", "10.000003")]),  # finite mean
    ("10.001667", [("2", "10"), ("1", "10.005")]),         # actual 30.00, receipt 30.01
    ("10.018333", [("2", "10"), ("1", "10.055")]),         # actual 30.06, receipt 30.05
    ("10.003333", [("2", "10"), ("0.999", "10.01")]),      # fewer shares
])
def test_average_discrepancies_cannot_be_smoothed_over(average, fills):
    with pytest.raises(PaperReadBlocked):
        match(average, fills)


def test_terminal_partial_needs_cash_and_every_execution(journal, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 1
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    oid = next(iter(client.accepted))
    order = client.accepted[oid]
    order.update(status="canceled", filled_qty="3", filled_at=None, filled_avg_price="100.003333")
    client.cash, client.held = Decimal("700.01"), {"A": Decimal(13)}
    receipt = rc1_supervised.run(journal, client, "recover", OPEN, digest)
    assert receipt["status"] == "partial"
    key = receipt["plan_approval_id"]
    selected = rc1_approval.load(journal, client.account_id, OPEN, key)
    rows, resolve = review(monkeypatch, journal, client, digest)
    fields = dict(terminal_id=oid, unattempted=["BIL"])
    first = dict(id="first", activity_type="FILL", order_id=order["id"], symbol="A", side="sell",
                 transaction_time=client.timestamp, qty="2", price="100")
    rows.append(first)
    with pytest.raises(PaperReadBlocked):
        resolve(**fields)
    rows.append(dict(first, id="second", qty="1", price="100.01"))
    with pytest.raises(PaperReadBlocked):
        resolve(**fields, cash="700")
    assert resolve(**fields) == dict(status="resolved", filled=0)
    assert rc1_resolution.closing(journal, selected, key) == (client.cash, client.held)
    assert len(client.accepted) == 1
