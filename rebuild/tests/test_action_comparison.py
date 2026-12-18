"""Controlled discrepancies in otherwise validated retrospective opening groups."""

from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch
from uuid import UUID

import pytest

from stocker_batch import rc1_actions, rc1_formation
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused
from test_rc1_grouped_dividends import BEFORE, D, EX, group
from tools.action_comparison import Group, compare


@pytest.fixture
def sample(group):
    panel, key, first, second, _ = group
    first.update(process_date=str(EX))
    second.update(process_date=str(EX))
    split = dict(id=str(UUID(int=3)), process_date=str(EX), symbol=first["symbol"],
                 ex_date=str(BEFORE), cusip=first["cusip"], old_rate=D(2), new_rate=D(3))
    panel.events[BEFORE, key] = [("forward_splits", split, True)]
    raw = deepcopy(dict(cash_dividends=[first, second], forward_splits=[split]))
    return panel, key, rc1_actions.Capture(*action_window(panel.days[0], EX), raw)


def test_all_opening_groups_are_compared_without_changing_the_inputs(sample):
    panel, key, capture = sample
    original = deepcopy((panel.events, capture))
    rows = compare(panel, capture)
    assert rows == (Group(BEFORE, key, 1, None, None, None), Group(EX, key, 2, None, None, None))
    assert [r.outcome for r in rows] == ["matched", "matched"]
    assert (panel.events, capture) == original
    panel.events[EX, key].reverse()
    assert compare(panel, capture) == rows


def test_refusals_retain_original_reason_even_with_another_scope_problem(sample):
    panel, key, capture = sample
    panel.grouped.clear()
    _, refused = compare(panel, capture)
    assert refused == Group(EX, key, 2, "RC1_FOREIGN_DIVIDEND_UNPROVEN", None, None)
    assert refused.outcome == "refused"
    capture.groups["cash_mergers"] = [dict(id=str(UUID(int=4)), effective_date=str(EX),
                                          process_date=str(EX), acquiree_symbol="OTHER")]
    approved, blocked = compare(panel, capture)
    assert approved.outcome == "matched"
    assert blocked == replace(refused, incomplete_roles=True)
    assert blocked.outcome == "refused"


@pytest.mark.parametrize("delivery", ["symbol", "cusip"])
def test_nested_delivery_found_through_either_participant_hint(sample, delivery):
    panel, _, capture = sample
    row = capture.groups["cash_dividends"][0]
    capture.groups["reorganizations"] = [dict(id=str(UUID(int=4)), effective_date=str(EX),
        process_date=str(EX), symbol="OTHER", stock_movements=[{delivery: row[delivery]}])]
    split, cash = compare(panel, capture)
    assert split.outcome == "matched"
    assert cash.outcome == "stricter" and cash.baseline is None
    assert cash.scope_error == "POSSIBLE_OVERLAP" and cash.component_error is None


def test_global_incompleteness_cannot_hide_a_direct_overlap(sample):
    panel, _, capture = sample
    name = capture.groups["cash_dividends"][0]["symbol"]
    capture.groups["cash_mergers"] = [dict(id=str(UUID(int=4)), effective_date=str(EX),
                                          process_date=str(EX), acquiree_symbol="OTHER")]
    capture.groups["stock_dividends"] = [dict(id=str(UUID(int=5)), ex_date=str(EX),
                                             process_date=str(EX), symbol=name)]
    _, cash = compare(panel, capture)
    assert cash.incomplete_roles and cash.scope_error == "POSSIBLE_OVERLAP"
    assert cash.outcome == "stricter"


def test_skipped_quiet_session_cannot_move_the_opening_boundary(sample):
    panel, _, capture = sample
    with pytest.raises(PlanningRefused):
        compare(replace(panel, days=panel.days[:50] + panel.days[51:]), capture)


def test_malformed_payment_is_visible_and_is_not_a_policy_refusal(sample):
    panel, key, capture = sample
    row = capture.groups["cash_dividends"][0]
    del row["payable_date"]
    capture.groups["cash_dividends"] = [row]
    panel.events[EX, key] = [("cash_dividends", deepcopy(row), True)]
    ordinary, invalid = compare(panel, capture)
    assert ordinary.outcome == "matched"
    assert invalid.outcome == "invalid" and invalid.baseline == "INVALID_DISTRIBUTION_INPUT"


def test_undated_alias_can_prevent_a_match_without_becoming_a_dated_event(sample):
    panel, _, capture = sample
    row = capture.groups["cash_dividends"][0]
    capture.groups["name_changes"] = [dict(id=str(UUID(int=4)), process_date=str(EX),
                                         old_symbol="PREV", new_symbol=row["symbol"])]
    rows = compare(panel, capture)
    assert len(rows) == 2
    assert all(r.scope_error == "RC1_ACTION_SCOPE_UNPROVEN" and r.outcome == "stricter" for r in rows)


def test_approval_with_wrong_split_ratio_or_lost_dividend_component_is_flagged(sample):
    panel, key, capture = sample
    split, = rc1_formation._actions(panel, BEFORE, key)
    dividends = rc1_formation._actions(panel, EX, key)
    wrong = [split.model_copy(update={"ratio": D(2)})]
    # First reader drops one source. The projection receives the complete group.
    with patch.object(rc1_formation, "_actions", side_effect=[wrong, dividends[:1], dividends]):
        rows = compare(panel, capture)
    assert [r.component_error for r in rows] == ["SPLIT_MISMATCH", "DIVIDEND_COMPONENT_MISMATCH"]
    assert all(r.outcome == "stricter" and r.baseline is None for r in rows)


@pytest.mark.parametrize("problem", ["group", "component", "repeat", "changed", "capture", "window"])
def test_partial_comparisons_cannot_be_reported_as_matches(sample, problem):
    panel, key, capture = sample
    if problem == "group":
        del panel.events[EX, key]
    elif problem == "component":
        panel.events[EX, key].pop()
    elif problem == "repeat":
        panel.events[EX, key].append(panel.events[EX, key][0])
    elif problem == "changed":
        capture.groups["cash_dividends"][0]["rate"] = D("0.50")
    elif problem == "capture":
        capture.groups.pop("forward_splits")
    else:
        capture = replace(capture, end=EX)
    with pytest.raises(PlanningRefused) as blocked:
        compare(panel, capture)
    assert blocked.value.reason == "ACTION_COMPARISON_INCOMPLETE"
