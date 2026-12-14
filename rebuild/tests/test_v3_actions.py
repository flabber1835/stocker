from decimal import Decimal as D

import pytest

from stocker_batch.v3_actions import CashDeal, Dividend, Split, settle
from stocker_batch.v3_entries import Holding


def position():
    return Holding(slot=2, security_id="A", issuer_id="I", shares="1.25", entry_signal="25",
                   peak="40", exit_reason="stop")


def test_split_then_dividend_and_cash_deal_preempt_exit():
    held = position()
    events = (CashDeal(security_id="A", cash_per_share=40),
              Dividend(security_id="A", per_share="1.25", source="regular"),
              Split(security_id="A", ratio="2"))
    today = settle((held,), (), events)
    assert today == settle((held,), (), events[::-1])
    assert today.holdings == () and today.released == ((2, "A"),)
    assert today.open_credit == 0 and today.close_credit == 100
    assert today.terminal == ("A",)
    assert sum(c.amount for c in today.claims) == D("3.125")
    tomorrow = settle((), today.claims, ())
    assert tomorrow.open_credit == D("3.125") and not tomorrow.claims
    assert settle((), tomorrow.claims, ()).open_credit == 0
    assert held.shares == D("1.25")


def test_delay_counts_decision_closes_and_keeps_dividends_distinct():
    events = (CashDeal(security_id="A", cash_per_share="8", delay=2),
              Dividend(security_id="A", per_share=2, source="one"),
              Dividend(security_id="A", per_share=2, source="two"))
    today = settle((position(),), (), events)
    assert len(today.claims) == 3 and today.open_credit == today.close_credit == 0
    next_day = settle((), today.claims, ())
    assert next_day.open_credit == 5 and next_day.close_credit == 0
    assert next_day.claims[0].amount == 10
    due = settle((), next_day.claims, ())
    assert due.open_credit == 0 and due.close_credit == 10 and not due.claims
    assert settle((), due.claims, ()).close_credit == 0


def test_duplicate_actions_and_missing_terms_refuse_before_payment():
    for action in (Split(security_id="A", ratio=2), CashDeal(security_id="A", cash_per_share=10),
                   Dividend(security_id="A", per_share=1, source="one")):
        with pytest.raises(ValueError, match="duplicate"):
            settle((position(),), (), (action, action))
    for value in (None, 0, -1, "NaN"):
        with pytest.raises(ValueError):
            CashDeal(security_id="A", cash_per_share=value)


def test_repeated_carried_claim_cannot_double_cash():
    event = Dividend(security_id="A", source="one", per_share=5)
    day = settle((position(),), (), (event,))
    with pytest.raises(ValueError, match="duplicate"):
        settle((position(),), day.claims * 2, ())


def test_unheld_terminal_is_a_veto_and_no_new_owner_gets_a_dividend():
    day = settle((), (), (Dividend(security_id="A", source="two", per_share=5),
                          CashDeal(security_id="A", cash_per_share=10)))
    assert day.terminal == ("A",)
    assert not day.released and not day.claims and day.close_credit == 0


def test_repeated_deal_while_a_claim_is_outstanding_refuses():
    event = CashDeal(security_id="A", cash_per_share=15, delay=1)
    day = settle((position(),), (), (event,))
    with pytest.raises(ValueError, match="duplicate"):
        settle((position(),), day.claims, (event,))


def test_split_does_not_change_signal_references_or_erase_exit():
    held = position()
    day = settle((held,), (), (Split(security_id="A", ratio="0.5"),))
    assert day.holdings == (held.model_copy(update={"shares": D("0.625")}),)
