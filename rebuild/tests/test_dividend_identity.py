"""Reviewed openings must not turn rounding differences into cash."""

from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest

from stocker_batch import rc1_actions, rc1_formation as formation
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused
from test_rc1_grouped_dividends import D, EX, group
from tools import action_comparison, paired_dividends, spin_replay


def test_last_two_of_three_change_the_comparison_outcome(group):
    panel, key, first, second, _ = group
    first.update(rate=D("0.10"), process_date=str(EX))
    second.update(rate=D("0.45"), process_date=str(EX))
    third = dict(second, rate=D("0.449999999999"), id=str(UUID(int=3)))
    panel.events[EX, key].append(("cash_dividends", third, True))
    capture = rc1_actions.Capture(*action_window(panel.days[0], EX),
                                  {"cash_dividends": [first, second, third]})
    result, = action_comparison.compare(panel, capture)
    assert result.outcome == "stricter" and result.baseline is None
    assert result.component_error == "DIVIDEND_IDENTITY_AMBIGUOUS"


@pytest.mark.parametrize("a,b", [
    ("0.0078124", "0.007812"),  # two representations of the same amount
    ("0.11", "0.12"),           # intervals touch
    ("0.03999", "0.04"),
    ("0.030", "0.03"),
])
def test_possible_aliases_are_neither_combined_nor_dropped(group, a, b):
    panel, key, first, second, _ = group
    first.update(rate=D(a), currency="USD")
    second.update(rate=D(b), record_date=str(EX), special=True)
    records = panel.events[EX, key]
    before = [dict(r) for _, r, _ in records]
    for _ in range(2):
        with pytest.raises(PlanningRefused) as stop:
            paired_dividends.distinct(panel, EX, key)
        assert stop.value.reason == "DIVIDEND_IDENTITY_AMBIGUOUS"
        records.reverse()
    assert [r for _, r, _ in records] == before


def test_disjoint_precision_and_separate_installments(group):
    panel, key, first, second, _ = group
    first.update(rate=D("0.110"))
    second.update(rate=D("0.120"))
    paired_dividends.distinct(panel, EX, key)
    second.update(rate=first["rate"], payable_date=str(EX + timedelta(days=1)))
    paired_dividends.distinct(panel, EX, key)
    first.update(rate=D("1e-999999"))
    with pytest.raises(PlanningRefused):
        paired_dividends.distinct(panel, EX, key)


@pytest.mark.parametrize("pending", [True, False])
def test_even_price_supported_total_cannot_authorize_two_claims(group, pending):
    panel, key, first, second, _ = group
    first.update(rate=D("0.50"))
    second.update(rate=D("0.499999999999"))
    # Native prices support this total and exclude each component on its own.
    assert len(formation._actions(panel, EX, key)) == 2
    with pytest.raises(PlanningRefused) as stop:
        paired_dividends.project(panel, EX, key)
    assert stop.value.reason == "DIVIDEND_IDENTITY_AMBIGUOUS"

    lots = (SimpleNamespace(security_id=key),)
    prior = SimpleNamespace(session=panel.days[-2], holdings=() if pending else lots,
                            entries=lots if pending else ())
    plan = SimpleNamespace(parent="another", day=EX + timedelta(days=1))
    with pytest.raises(PlanningRefused) as stop:
        spin_replay.market(panel, len(panel.days) - 1, panel.histories(len(panel.days) - 1),
                           prior, prior, plan)
    assert stop.value.reason == "DIVIDEND_IDENTITY_AMBIGUOUS"
    prior.entries = prior.holdings = ()
    assert not spin_replay.market(panel, len(panel.days) - 1, panel.histories(len(panel.days) - 1),
                                  prior, prior, plan)[0].events
