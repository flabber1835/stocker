"""Market-wide coverage at the participant boundary, independent of payment authorization."""

from decimal import Decimal
from itertools import combinations_with_replacement
from uuid import UUID

import pytest

from stocker_batch import rc1_action_index, rc1_actions, rc1_auto_review, v3_feed
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused
from test_v3_feed import CASH, DAY, listing


# One real participant shape per US market data family. In particular, an
# undated redemption must never inherit its payment or processing date.
SECURITY = dict(symbol="XY", cusip="123456789")
NAMES = dict(old_symbol="XY", old_cusip="123456789", new_symbol="NEXT", new_cusip="987654321")
MERGER = dict(acquirer_symbol="OTHER", acquirer_cusip="987654321",
              acquiree_symbol="XY", acquiree_cusip="123456789", effective_date=str(DAY))
CHILD = dict(source_symbol="XY", source_cusip="123456789", new_symbol="NEXT", new_cusip="987654321",
             ex_date=str(DAY))
EX = dict(SECURITY, ex_date=str(DAY))
CASES = {
    "capital_gains_distributions": EX,
    "cash_dividends": CASH,
    "stock_dividends": EX,
    "forward_splits": dict(EX, new_rate=Decimal(2), old_rate=Decimal(1)),
    "reverse_splits": dict(symbol="XY", old_cusip="123456789", new_cusip="123456789",
                           new_rate=Decimal(1), old_rate=Decimal(2), ex_date=str(DAY)),
    "unit_splits": dict(NAMES, alternate_symbol="ALT", alternate_cusip="111111111", effective_date=str(DAY)),
    "spin_offs": CHILD, "rights_distributions": CHILD,
    "cash_mergers": MERGER, "stock_mergers": MERGER, "stock_and_cash_mergers": MERGER,
    "name_changes": NAMES,
    "reorganizations": dict(SECURITY, effective_date=str(DAY), stock_movements=[{"symbol": "NEXT"}]),
    "worthless_removals": SECURITY, "partial_calls": SECURITY,
    "redemptions": dict(SECURITY, payable_date=str(DAY), rate=Decimal(0)),
}


def capture(*families):
    groups = {}
    for i, family in enumerate(families, 1):
        row = dict(CASES[family], process_date=str(DAY), id=str(UUID(int=i)))
        if family == "cash_dividends":
            row["rate"] = Decimal(f"{i}.00")
        groups.setdefault(family, []).append(row)
    return rc1_actions.Capture(*action_window(DAY, DAY), groups)


def test_every_catalog_entry_has_an_independent_example():
    assert len(CASES) == 16
    assert CASES.keys() == rc1_actions.ACTION_FAMILIES.keys()
    assert list(rc1_auto_review._scoped(capture(), {"XY": listing().cusip})) == []


@pytest.mark.parametrize("family", CASES)
def test_primary_party_is_visible_and_an_unrelated_listing_is_quiet(family):
    source = capture(family)
    record, = rc1_action_index.build(source.groups).events
    assert record.kind == family and record.session == (
        DAY if {"effective_date", "ex_date"} & CASES[family].keys() else None)
    assert any(p.symbol == "XY" and p.cusip == listing().cusip for p in record.participants)
    assert list(rc1_auto_review._scoped(source, {"AWAY": "333333333"})) == []
    if family in {"cash_dividends", "forward_splits", "reverse_splits"}:
        event, = v3_feed.observe(source, DAY, {"s": listing()})
        assert event.event.security_id == "s"
    else:
        with pytest.raises(PlanningRefused):
            v3_feed.observe(source, DAY, {"s": listing()})


@pytest.mark.parametrize("left,right", combinations_with_replacement(CASES, 2))
def test_two_events_cannot_disappear_or_become_an_automatic_mixed_payment(left, right):
    for pair in ((left, right), (right, left)):
        source = capture(*pair)
        observed = rc1_action_index.build(source.groups).events
        assert [e.kind for e in observed] == list(pair)
        if left == right == "cash_dividends":
            rows = list(rc1_auto_review._scoped(source, {"XY": listing().cusip}))
            assert [row["rate"] for row in rows] == [1, 2]
            terms = v3_feed.observe(source, DAY, {"s": listing()}, allow_groups=True)
            assert [item.event.per_share for item in terms] == [1, 2]
        else:
            with pytest.raises(PlanningRefused):
                list(rc1_auto_review._scoped(source, {"XY": listing().cusip}))
            with pytest.raises(PlanningRefused):
                v3_feed.observe(source, DAY, {"s": listing()}, allow_groups=True)
