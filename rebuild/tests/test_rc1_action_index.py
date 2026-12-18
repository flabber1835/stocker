"""Scope diagnostics never turn a processing date or search hint into proof."""

from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from stocker_batch import rc1_actions, rc1_action_index as index
from stocker_batch.planning import PlanningRefused


DAY = date(2026, 5, 18)
LATER = DAY + timedelta(days=2)
ROW = dict(id=str(UUID(int=1)), process_date=str(LATER))
CASH = dict(ROW, symbol="BUY", cusip="594918104", ex_date=str(DAY),
            rate=Decimal("0.15"), payable_date="2026-06-01")
DEAL = dict(ROW, effective_date=str(DAY), acquirer_symbol="BUY", acquirer_cusip="594918104",
            acquiree_symbol="SELL", acquiree_cusip="037833100")
REORG = dict(ROW, effective_date=str(DAY), symbol="OTHER", cusip="CODE")
RENAME = dict(ROW, old_symbol="OLD", old_cusip="PREV", new_symbol="BUY", new_cusip="594918104")


@pytest.mark.parametrize("kind", [
    "capital_gains_distributions", "cash_dividends", "forward_splits", "stock_dividends",
])
def test_dates_and_original_fingerprint(kind):
    result = index.build({kind: [CASH]})
    event, = result.related(DAY, "BUY", CASH["cusip"])
    assert (event.session, event.ex_date, event.effective_date) == (DAY, DAY, None)
    assert (event.process_date, event.payable_date) == (LATER, date(2026, 6, 1))
    assert event.fingerprint == rc1_actions.fingerprint(kind, CASH)
    assert result.related(LATER, "BUY", CASH["cusip"]) == ()


@pytest.mark.parametrize("kind", ["cash_mergers", "stock_mergers", "stock_and_cash_mergers"])
def test_both_merger_roles_without_inheriting_counterparty_actions(kind):
    other = dict(CASH, id=str(UUID(int=2)), symbol="SELL", cusip="037833100")
    result = index.build({kind: [DEAL], "cash_dividends": [other]})
    deal, = result.related(DAY, "BUY", CASH["cusip"])
    assert deal.kind == kind and deal.session == DAY
    assert deal.participants == (
        index.Participant("acquiree", "SELL", "037833100"),
        index.Participant("acquirer", "BUY", "594918104"),
    )
    assert result.related(DAY, "SELL", other["cusip"]) == result.events


@pytest.mark.parametrize("kind", ["spin_offs", "rights_distributions"])
def test_source_and_distribution_are_separate_roles(kind):
    row = dict(ROW, ex_date=str(DAY), source_symbol="PARENT", new_symbol="CHILD", new_cusip="NEW")
    event, = index.build({kind: [row]}).related(DAY, "CHILD", "NEW")
    assert event.participants == (
        index.Participant("source", "PARENT", None), index.Participant("new", "CHILD", "NEW"))


def test_repeated_roles_and_nested_cusip_only_delivery_count_each_event_once():
    unit = dict(RENAME, effective_date=str(DAY), alternate_symbol="UNIT", alternate_cusip="ALT")
    reverse = dict(ROW, id=str(UUID(int=2)), ex_date=str(DAY), symbol="BUY",
                   old_cusip="BEFORE", new_symbol="BUY", new_cusip="594918104")
    movements = [dict(symbol="BUY", new_rate=Decimal("1")), dict(cusip="594918104", source_rate=Decimal("3"))]
    reorg = dict(REORG, id=str(UUID(int=3)), stock_movements=movements)
    result = index.build(dict(unit_splits=[unit], reverse_splits=[reverse], reorganizations=[reorg]))
    first, second, third = result.related(DAY, "BUY", "594918104")
    assert result.related(DAY, "UNIT", "ALT") == (first,)
    assert [p.role for p in first.participants] == ["old", "new", "alternate"]
    assert [(p.role, p.cusip) for p in second.participants] == [("old", "BEFORE"), ("new", "594918104")]
    assert third.participants[1:] == (index.Participant("delivery", "BUY", None),
                                     index.Participant("delivery", None, "594918104"))
    nested = dict(reorg, stock_movements=movements[1:])
    result = index.build(dict(cash_mergers=[DEAL], reorganizations=[nested]))
    assert [e.kind for e in result.related(DAY, "BUY", "594918104")] == ["cash_mergers", "reorganizations"]


@pytest.mark.parametrize("hint", [dict(aliases=("OLD",)), dict(codes=("PREV",))])
def test_former_symbol_and_code_are_candidate_conflicts(hint):
    cash = dict(CASH, id=str(UUID(int=2)), symbol="OLD", cusip="PREV")
    groups = dict(cash_mergers=[DEAL], cash_dividends=[cash])
    result = index.build(groups)
    assert result.related(DAY, "BUY", "594918104", **hint) == result.events
    rename = dict(RENAME, id=str(UUID(int=3)), effective_date="2026-01-30")
    linked = index.build(groups | dict(name_changes=[rename]))
    assert linked.related(DAY, "BUY", "594918104") == result.events


@pytest.mark.parametrize("kind,row", [
    ("name_changes", RENAME),
    ("partial_calls", dict(ROW, symbol="BUY")),
    ("worthless_removals", dict(ROW, symbol="BUY")),
])
def test_undated_actions_block_only_affected_identities_across_dates(kind, row):
    result = index.build({kind: [row]})
    assert result.events[0].session is None
    for day in DAY, LATER:
        assert result.related(day, "OTHER", "CODE") == ()
        with pytest.raises(PlanningRefused):
            result.related(day, "BUY", "594918104")


@pytest.mark.parametrize("kind,row", [
    ("cash_mergers", dict(DEAL, acquirer_symbol=None, acquirer_cusip=None)),
    ("reverse_splits", dict(ROW, symbol="SELL", ex_date=str(DAY), old_cusip="037833100")),
    ("reorganizations", dict(REORG, symbol="SELL", stock_movements=None)),
])
def test_unknown_optional_role_blocks_the_matched_event(kind, row):
    result = index.build({kind: [row]})
    assert result.events[0].incomplete
    assert result.related(LATER, "SELL", "037833100") == ()
    assert result.related(DAY, "XYZ", "UNRELATED") == ()
    with pytest.raises(PlanningRefused):
        result.related(DAY, "SELL", "037833100")


def test_secondary_identifier_preserved_in_fingerprint_without_hiding_participants():
    row = dict(CASH, isin="US5949181045")
    event, = index.build(dict(cash_dividends=[row])).related(DAY, "BUY", CASH["cusip"])
    assert event.fingerprint == rc1_actions.fingerprint("cash_dividends", row)
    assert event.fingerprint != rc1_actions.fingerprint("cash_dividends", CASH)
    for code in (None, "OTHER"):
        result = index.build(dict(cash_dividends=[dict(row, symbol="OLD", cusip=code)]))
        assert result.related(DAY, "BUY", CASH["cusip"]) == result.events


def test_missing_role_blocks_strict_qualification_even_on_unmatched_names():
    other = dict(DEAL, acquirer_symbol=None, acquirer_cusip=None)
    reverse = dict(ROW, symbol="OLD", ex_date=str(DAY), old_cusip="BEFORE", new_cusip="")
    for group in (dict(cash_mergers=[other]), dict(reverse_splits=[reverse])):
        result = index.build(group)
        assert result.related(DAY, "DIFFERENT", "UNRELATED") == ()
        result.require_complete_roles(LATER)
        with pytest.raises(PlanningRefused):
            result.require_complete_roles(DAY)
    delivery = dict(REORG, stock_movements=[dict(symbol="", cusip="594918104")])
    result = index.build(dict(reorganizations=[delivery]))
    assert result.related(DAY, "BUY", "594918104") == result.events


def test_overlapping_reads_preserve_distinct_ids_and_reject_changed_versions():
    second = dict(CASH, id=str(UUID(int=2)))
    groups = dict(cash_dividends=[second, CASH])
    original = deepcopy(groups)
    result = index.build(groups, dict(cash_dividends=[CASH]))
    assert groups == original
    assert [e.identifier.int for e in result.events] == [1, 2]
    assert result.events == index.build(dict(cash_dividends=[CASH, second]), groups).events
    with pytest.raises(PlanningRefused) as error:
        index.build(groups, dict(cash_dividends=[dict(CASH, rate=Decimal("0.16"))]))
    assert error.value.reason == "RC1_ACTION_VERSION_CONFLICT"
    with pytest.raises(PlanningRefused):
        index.build(dict(cash_dividends=[CASH, CASH]))


@pytest.mark.parametrize("groups", [
    {"unknown": []}, {"cash_dividends": {}}, {"cash_dividends": [None]},
    {"cash_dividends": [dict(CASH, id=str(UUID(int=0)))]},
    {"cash_dividends": [dict(CASH, process_date="yesterday")]},
    {"cash_dividends": [dict(CASH, effective_date=str(LATER))]},
    {"cash_dividends": [dict(CASH, new_symbol="MISSING")]},
    {"cash_dividends": [dict(CASH, additional=[{"symbol": "MISSING"}])]},
    {"cash_mergers": [dict(DEAL, acquirer_symbol=" BUY")]},
    {"cash_mergers": [dict(DEAL, acquiree_symbol=None, acquiree_cusip=None)]},
    {"reorganizations": [dict(REORG, stock_movements={})]},
    {"reorganizations": [dict(REORG, stock_movements=[{"extra_symbol": "MISSING"}])]},
    {"reorganizations": [dict(REORG, stock_movements=[{}])]},
])
def test_unknown_scope_cannot_pass_as_no_action(groups):
    with pytest.raises(PlanningRefused):
        index.build(groups)
