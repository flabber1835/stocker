"""Common opening interpretation before strategy or execution effects."""

from datetime import timedelta
from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch import figi, rc1_event_parser as parser, v3_feed
from stocker_batch.planning import PlanningRefused
from test_v3_feed import CASH, DAY, feed, listing
from test_v3_feed_mergers import deal


def group(*rows, kind="cash_dividends", **kwargs):
    return parser.parse("holding", DAY, listing(), [(kind, r, True) for r in rows], **kwargs)


def test_sort_by_payment_id_and_keep_distinct_pay_dates():
    second = dict(CASH, id=str(UUID(int=17)), payable_date="2026-12-30")
    parsed = group(second, CASH)
    assert parsed.rows == (CASH, second)
    assert parsed.evidence() == v3_feed.observe(feed(cash_dividends=[second, CASH]), DAY,
                                                {"holding": listing()}, allow_groups=True)


@pytest.mark.parametrize("edits", [
    dict(id=str(UUID(int=0))), dict(id=None), dict(cusip="000000001"), dict(symbol="OTHER"),
    dict(effective_date="2026-11-25"), dict(ex_date="2026-11-25"), dict(declaration_date="2026-11-25"),
    dict(record_date="2027-01-01"), dict(payable_date=None), dict(currency="EUR"), dict(due_bill_on_date=str(DAY)),
    dict(rate=1.0), dict(rate=D("NaN")), dict(rate=D("0")), dict(special=0), dict(foreign=0),
])
def test_one_bad_component_blocks_the_group(edits):
    with pytest.raises(PlanningRefused):
        group(dict(CASH, id=str(UUID(int=19)), payable_date="2026-12-30"), CASH | edits)


def test_no_unmatched_repeated_mixed_or_stale_participant():
    cash = "cash_dividends", CASH, True
    for records in ([], [cash, cash], [("cash_dividends", CASH, False)],
                    [cash, ("forward_splits", dict(CASH, id=str(UUID(int=12))), True)]):
        with pytest.raises(PlanningRefused):
            parser.parse("holding", DAY, listing(), records)
    with pytest.raises(PlanningRefused):
        parser.parse("holding", DAY, listing(DAY-timedelta(days=1)), [cash])


@pytest.mark.parametrize("rate", ["0.57", "0.571", "0.58"])
def test_touching_or_overlapping_payment_intervals_cannot_be_valued(rate):
    parsed = group(CASH, dict(CASH, rate=D(rate), id=str(UUID(int=9))))
    with pytest.raises(PlanningRefused) as fault:
        parsed.evidence()
    assert fault.value.reason == "DIVIDEND_IDENTITY_AMBIGUOUS"


def test_split_and_deal_authority_cannot_cross_securities_or_families():
    row, approved = deal("holding", "XY", listing().cusip, DAY)
    assert group(row, kind="cash_mergers", deal=approved).evidence()[0].event == approved.terms
    split = dict(symbol="XY", cusip=listing().cusip, ex_date=str(DAY),
                 id=CASH["id"], old_rate=D(2), new_rate=D(3))
    assert group(split, kind="forward_splits").evidence()[0].event.ratio == D("1.5")
    with pytest.raises(PlanningRefused):
        group(row, kind="cash_mergers")
    with pytest.raises(PlanningRefused):
        group(split, kind="forward_splits", deal=approved)
    with pytest.raises(PlanningRefused):
        parser.parse("different", DAY, listing(), [("cash_mergers", row, True)], deal=approved)


def test_classification_and_unpriced_terms_are_separate():
    receipt = figi.Decision(status="eligible", kind="ADR", broad="Depositary Receipt")
    common = figi.Decision(status="eligible", kind="Common Stock", broad="Common Stock")
    event = group(dict(CASH, foreign=True))
    assert event.pending(receipt) and not event.pending(common)
    for decision in (None, receipt.model_copy(update={"status": "excluded"}),
                     common.model_copy(update={"broad": receipt.broad})):
        with pytest.raises(PlanningRefused):
            event.pending(decision)
    for row in (CASH, dict(CASH, foreign=True, special=True)):
        with pytest.raises(PlanningRefused):
            group(row).pending(receipt)
    with pytest.raises(PlanningRefused):
        event.evidence()
