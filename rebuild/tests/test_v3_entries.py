from decimal import Decimal as D, localcontext

import pytest

from stocker_batch.v3_entries import Entry, Quote, fill_entries, target_dollars


def order(slot, intended="100"):
    return Entry(slot=slot, security_id=f"S{slot}", issuer_id=f"I{slot}", intended=intended)


def test_close_gate_does_not_require_one_share():
    assert target_dollars(D(50000), D("50.000000000001")) is None
    assert target_dollars(D(50000), D("50.000000000002")) == 2500


def test_cash_cap_cents_fee_and_nine_place_quantity():
    quotes = {"S0": Quote(raw_open="180", signal_open="360")}
    with localcontext() as ctx:
        ctx.prec = 8
        cash, lots = fill_entries(D("75.009"), (order(0),), quotes)
    lot, = lots
    assert lot.shares == D("0.416250416")
    assert cash == D("75.009") - lot.shares * D("180.18")
    assert cash >= D(".009")
    assert lot.entry_signal == 360 and lot.peak is None and lot.age == 0
    assert not lot.reviewed and not lot.exit_reason


def test_slot_priority_gap_and_dust():
    quotes = {f"S{i}": Quote(raw_open="10", signal_open="10") for i in range(3)}
    cash, lots = fill_entries(D("110.119"), (order(2), order(1), order(0, "100.109")), quotes)
    assert [(h.slot, h.shares) for h in lots] == [(0, 10), (1, 1)]
    assert cash == D(".009")
    assert fill_entries(D(".009"), (order(0),), quotes) == (D(".009"), ())


def test_duplicate_admission_and_unpriced_order_cannot_spend():
    with pytest.raises(ValueError, match="duplicate"):
        fill_entries(D(100), (order(0), order(0)), {})
    with pytest.raises(ValueError, match="opening"):
        fill_entries(D(100), (order(0),), {})
    with pytest.raises(ValueError):
        Quote(raw_open="NaN", signal_open=1)


def test_invalid_capital_cannot_generate_an_intent():
    for nav, cash in [("0", "0"), ("1", "NaN"), ("inf", "40"), ("50", "51"), ("1", "-1")]:
        with pytest.raises(ValueError):
            target_dollars(D(nav), D(cash))
