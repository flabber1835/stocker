"""Compare actual shadow settlement with hand-calculated, separate source claims."""

from datetime import timedelta
from fractions import Fraction
from unittest.mock import patch

import pytest

from stocker_batch import figi, rc1_formation
from stocker_batch.planning import PlanningRefused
from stocker_batch.v3_actions import settle
from stocker_batch.v3_entries import Holding
from test_rc1_grouped_dividends import D, EX, group
from tools.paired_dividends import Payment, Projection, project


def test_convert_to_reference_units_only_after_exact_sum():
    result = Projection("stock", EX, (Payment("a", EX, D(".1")), Payment("b", EX, D(".2"))))
    assert result.bar_rate() == .3


def test_two_sources_two_lots_one_aggregate_rate_and_no_double_credit(group):
    panel, key, first, second, _ = group
    panel.classifications[panel.stocks[key].asset.asset_id] = figi.Decision(
        status="eligible", kind="Common Stock", broad="Common Stock")
    later = EX + timedelta(days=9)
    second["payable_date"] = str(later)
    result = project(panel, EX, key)
    assert result.payments == (Payment(first["id"], EX, D(".25")), Payment(second["id"], later, D(".75")))
    assert result.bar_rate() == 1.
    panel.events[EX, key].reverse()
    assert project(panel, EX, key) == result

    lots = tuple(Holding(slot=i, security_id=s, issuer_id=s, shares=q, entry_signal="20")
                 for i, (s, q) in enumerate(((key, "1.4"), (key, "1"), ("other", "60"))))
    expected = {first["id"]: Fraction(3, 5), second["id"]: Fraction(9, 5)}
    assert result.expected_claims(lots) == expected
    assert not result.expected_claims(lots[-1:])
    with pytest.raises(PlanningRefused):
        result.expected_claims(lots + lots)
    earned = settle(lots, (), tuple(rc1_formation._actions(panel, EX, key)))
    assert not earned.open_credit and not earned.close_credit
    assert len(earned.claims) == 2 and {c.source: c.amount for c in earned.claims} == expected
    paid = settle((), earned.claims, ())
    assert paid.open_credit == D("2.4") and not paid.claims
    assert not settle((), paid.claims, ()).open_credit


@pytest.mark.parametrize("fault", ["omit", "duplicate", "rate", "source", "security", "identity", "date"])
def test_a_shared_validation_error_cannot_hide_a_lost_or_changed_payment(group, fault):
    panel, key, first, second, _ = group
    panel.classifications[panel.stocks[key].asset.asset_id] = figi.Decision(
        status="eligible", kind="Common Stock", broad="Common Stock")
    events = rc1_formation._actions(panel, EX, key)
    if fault == "omit":
        events.pop()
    elif fault == "duplicate":
        events[1] = events[0]
    elif fault == "identity":
        second["symbol"] = "DIFFERENT"
    elif fault == "date":
        second["payable_date"] = str(EX - timedelta(days=1))
    else:
        field, value = {"rate": ("per_share", D(".5")), "source": ("source", "unverified"),
                        "security": ("security_id", "other")}[fault]
        events[0] = events[0].model_copy(update={field: value})
    with patch.object(rc1_formation, "_actions", return_value=events), pytest.raises(PlanningRefused):
        project(panel, EX, key)


def test_missing_price_evidence_remains_a_refusal(group):
    panel, key, *_ = group
    panel.classifications[panel.stocks[key].asset.asset_id] = figi.Decision(
        status="eligible", kind="Common Stock", broad="Common Stock")
    panel.grouped.clear()
    with pytest.raises(PlanningRefused):
        project(panel, EX, key)
