from decimal import Decimal as D

import pytest

from stocker_batch.v3_actions import CashDeal, settle
from stocker_batch.v3_distributions import Conversion, Spin
from stocker_batch.v3_entries import Holding, Quote
from stocker_batch.v3_ownership import observe


def lot(slot=0, shares="1.25"):
    return Holding(slot=slot, security_id="A", issuer_id="IA", shares=shares,
                   entry_signal=80, peak=100, reviewed=True, age=130, exit_reason="stop")


def deal(**changes):
    return Conversion(**{"security_id": "A", "delivered": "B", "issuer_id": "IB",
                         "ratio": "0.5", "source_scale": 2, **changes})


quotes = {"A": Quote(raw_open=20, signal_open=40), "B": Quote(raw_open=30, signal_open=90),
          "C": Quote(raw_open=5, signal_open=5)}


def test_mixed_delivery_aggregates_before_floor_and_rebases_once():
    result = settle((lot(0), lot(1)), (), (deal(cash_per_share="1", residual_price=20),), quotes)
    assert result.open_credit == 0 and result.close_credit == D("7.5")
    assert not result.released and result.terminal == ("A",)
    assert [h.shares for h in result.holdings] == [D("0.5"), D("0.5")]
    for held in result.holdings:
        assert (held.entry_signal, held.peak) == (240, 300)
        assert held.security_id == "B" and held.issuer_id == "IB"
        assert held.reviewed and held.age == 130 and held.exit_reason == "stop"


def test_reviewed_half_up_and_wholly_cash_delivery():
    action = deal(ratio="0.0625", rounding="half_up")
    result = settle((lot(shares="24"),), (), (action,), quotes)
    assert result.holdings[0].shares == 2 and result.close_credit == 0
    assert settle((lot(shares="23.999999999"),), (), (action,), quotes).holdings[0].shares == 1
    cash = settle((lot(),), (), (deal(residual_price=20, delay=1),), quotes)
    assert not cash.holdings and cash.released == ((0, "A"),)
    assert cash.claims[0].amount == D("12.5")


@pytest.mark.parametrize(("shares", "received"), [("69", 4), ("24", 2)])
def test_stock_only_rounding_does_not_move_stop_or_review_basis(shares, received):
    action = deal(ratio="0.0625", rounding="half_up")
    source = lot(shares=shares).model_copy(update={"exit_reason": None})
    held, = settle((source,), (), (action,), quotes).holdings
    # One for sixteen, with signal scales of two before and three after.
    assert held.shares == received
    assert held.entry_signal == 1920
    assert held.peak == 2400
    assert observe(held, D("1680.01"), qualified=True).exit_reason is None
    assert observe(held, D("1680"), qualified=True).exit_reason == "stop"


def test_rounded_mixed_consideration_still_uses_the_actual_package():
    action = deal(ratio="0.0625", rounding="half_up", cash_per_share=5)
    result = settle((lot(shares="24"),), (), (action,), quotes)
    held, = result.holdings
    assert result.close_credit == 120 and held.shares == 2
    # $120 cash plus two $30 shares, at a delivered signal open of $90.
    assert held.peak == 600


def test_simultaneous_children_change_parent_basis_once():
    first = Spin(security_id="A", child="B", ratio="0.5", residual_price=29)
    second = Spin(security_id="A", child="C", ratio=1)
    result = settle((lot(shares="3"),), (), (first, second), quotes)
    assert result == settle((lot(shares="3"),), (), (second, first), quotes)
    parent, = result.holdings
    assert parent.shares == 3 and parent.peak == 50 and parent.entry_signal == 40
    assert parent.exit_reason == "stop" and parent.age == 130
    assert result.open_credit == D(45) * D("0.999") + D("14.5")
    assert not result.close_credit


def test_incomplete_or_ambiguous_delivery_blocks_the_entire_transition():
    child = Spin(security_id="A", child="C", ratio=1)
    for actions in [(deal(),), (child, child), (deal(), CashDeal(security_id="A", cash_per_share=10)),
                    (child, Spin(security_id="A", child="B", ratio=1))]:
        with pytest.raises(ValueError):
            settle((lot(),), (), actions, quotes)
    with pytest.raises(ValueError, match="opening"):
        settle((lot(),), (), (deal(residual_price=20),), {})


def test_exact_entitlement_boundary_and_inherited_opening_terms():
    amount = "1." + "9" * 70
    result = settle((lot(shares=amount),), (), (deal(residual_price=20),), quotes)
    assert not result.holdings
    historical = deal(cash_per_share=5, credit="open")
    day = settle((lot(shares=2),), (), (historical,), quotes)
    assert day.open_credit == 10 and day.close_credit == 0
    with pytest.raises(ValueError):
        deal(credit="open", delay=1)
