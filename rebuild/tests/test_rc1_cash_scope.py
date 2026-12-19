"""A cash purchase can leave an unheld buyer's price usable without identifying other buyers."""

from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from stocker_batch import rc1_actions, rc1_cash_scope
from stocker_batch.planning import PlanningRefused
from test_rc1_action_index import CASH, DAY, DEAL, LATER

PRIOR = DAY - timedelta(days=3)
NAMED = dict(DEAL, rate=Decimal(12), payable_date=str(LATER))
OTHER = dict(id=str(UUID(int=2)), acquiree_symbol="ELSE", acquiree_cusip="02079K305",
             effective_date=str(DAY), process_date=str(LATER), payable_date=str(LATER), rate=Decimal("1.25"))
REMOVAL = dict(id=str(UUID(int=3)), symbol=DEAL["acquiree_symbol"], cusip=DEAL["acquiree_cusip"],
               process_date=str(LATER + timedelta(days=14)))
EXTRA = dict(id=str(UUID(int=4)), process_date=str(DAY))


def check(others=(), deal=NAMED, **groups):
    groups["cash_mergers"] = [deal, *others]
    scope = rc1_cash_scope.Scope(groups)
    return scope.check(scope.index.events[0], PRIOR)


@pytest.mark.parametrize("offset", range(4))
def test_known_target_stays_visible_and_no_other_consumer_gets_a_waiver(offset):
    when = PRIOR + timedelta(days=offset)
    row = dict(OTHER, effective_date=str(when))
    groups = dict(cash_mergers=[NAMED, row], worthless_removals=[REMOVAL])
    original = deepcopy(groups)
    scope = rc1_cash_scope.Scope(groups)
    index = scope.index
    assert scope.check(index.events[0], PRIOR) == rc1_cash_scope.Evidence(
        (rc1_actions.fingerprint("cash_mergers", row),), rc1_actions.fingerprint("worthless_removals", REMOVAL))
    assert groups == original
    with pytest.raises(PlanningRefused):
        index.require_complete_roles(when)
    with pytest.raises(PlanningRefused):
        index.related(DAY, REMOVAL["symbol"], REMOVAL["cusip"])


@pytest.mark.parametrize("change", [
    dict(acquirer_cusip="594918104"), dict(acquirer_symbol="BUY"), dict(acquirer_symbol=None),
    dict(acquiree_cusip="02079K306"), dict(acquiree_cusip="594918104"), dict(acquiree_symbol="SELL"),
    dict(acquiree_symbol="buy"), dict(currency="CAD"), dict(rate=Decimal(0)), dict(rate="2.0"),
    dict(new_rate=Decimal(1)), dict(payable_date=None), dict(payable_date=str(PRIOR)), dict(effective_date=None),
])
def test_a_blank_or_ambiguous_row_is_not_a_cash_only_proof(change):
    assert check([dict(OTHER, **change)]) is None


def test_repeated_target_and_indirect_links_are_conflicts():
    assert check([OTHER, dict(OTHER, **EXTRA)]) is None
    named = dict(OTHER, **EXTRA, acquirer_symbol="NEW", acquirer_cusip="023135106")
    assert check([OTHER, named]) is None
    assert check([OTHER], name_changes=[dict(EXTRA, old_symbol="ELSE", new_symbol="BUY",
                                              effective_date=str(LATER))]) is None
    assert check([OTHER], cash_dividends=[dict(CASH, **EXTRA, symbol="ELSE", cusip=OTHER["acquiree_cusip"],
                                               isin="US5949181045", ex_date=str(LATER))]) is None
    assert check(name_changes=[dict(EXTRA, old_symbol="SELL", new_symbol="BUY",
                                    effective_date=str(LATER))]) is None


@pytest.mark.parametrize("change", [
    dict(symbol="OTHER"), dict(cusip=OTHER["acquiree_cusip"]), dict(rate=Decimal(0)),
    dict(process_date=str(DAY)), dict(ex_date=str(DAY)), dict(effective_date=str(DAY)),
])
def test_removal_must_only_name_the_exact_target_and_have_no_terms(change):
    assert check(worthless_removals=[dict(REMOVAL, **change)]) is None


def test_no_general_exemption_for_incomplete_roles_or_other_mentions():
    removal = dict(worthless_removals=[REMOVAL])
    assert check(deal=DEAL, **removal) is None
    assert check(**removal, cash_dividends=[dict(CASH, **EXTRA, symbol="SELL", ex_date=str(LATER))]) is None
    reorg = dict(EXTRA, symbol="ELSE", effective_date=str(PRIOR + timedelta(days=1)))
    assert check(reorganizations=[reorg]) is None
    for party in ("acquirer", "acquiree"):
        role = dict(cusip=DEAL[party + "_cusip"])
        assert check(**removal, reorganizations=[dict(reorg, stock_movements=[role])]) is None
