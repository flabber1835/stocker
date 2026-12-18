"""Exercise the same session reader with and without reviewed study supplements."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import pytest

from stocker_batch import rc1_event_history as history, rc1_event_parser as parser
from stocker_batch import rc1_formation as formation, v3_pending, wealth_v3
from stocker_batch.planning import PlanningRefused
from test_pending_replay import _book
from test_rc1_formation import D, DAYS, panel
from test_rc1_formation_dividends import BEFORE, EX, case
from test_rc1_grouped_dividends import group
from test_review_dividends import classify, notices
from test_review_spin import CHILD, DAY, case as spin_case
from test_spin_replay import prior
from tools import pending_replay, review_spin, spin_replay


def _market(panel, book, **kwargs):
    end = panel.days.index(book.session) + 1
    previous = SimpleNamespace(session=book.session, prices={})
    return history.market(panel, end, panel.histories(end), book, previous, **kwargs)[0]


@pytest.mark.parametrize("buying", [False, True])
def test_weekend_boundary_blocks_holdings_and_entries_outside_leadership(buying):
    data = panel()
    key = str(UUID(int=30))
    row = dict(id=str(UUID(int=130)), acquirer_symbol="A30", acquiree_symbol="OTHER",
               process_date=str(DAYS[-2]), effective_date=str(DAYS[-3] + timedelta(days=1)))
    data.boundaries.update(formation.rc1_history.action_index({"stock_mergers": [row]}))
    with pytest.raises(PlanningRefused) as blocked:
        _market(data, _book(key, DAYS[-3], buying=buying))
    assert blocked.value.reason == "RC1_ACTION_DATE_INVALID"


@pytest.mark.parametrize("kind", ["ADR", "GDR", "NY Reg Shrs", "Common Stock"])
def test_no_artificial_spin_plan_or_missing_class_fallback(case, kind):
    data, key, row, _ = case
    row["record_date"] = str(EX)
    book = _book(key)
    with pytest.raises(PlanningRefused) as error:
        _market(data, book)
    assert error.value.reason == "DIVIDEND_CLASS_UNPROVEN"
    classify(data, key, kind)
    records = data.events[EX, key]
    with patch.object(parser, "parse", wraps=parser.parse) as parse:
        result = _market(data, book)
    parse.assert_called_once()
    assert parse.call_args.args[3] is records and data.events[EX, key] is records
    assert pending_replay.market is history.market
    if kind == "Common Stock":
        assert result.events == tuple(formation._actions(data, EX, key))
    else:
        event, = result.events
        assert isinstance(event, v3_pending.Notice) and event.confirmed_price
        earned = wealth_v3.advance(book, result)
        assert earned.book.pending and not earned.book.claims
        if kind == "ADR":
            confirmed = _market(data, book, histories={key: notices(1)})
            assert confirmed.events == tuple(formation._actions(data, EX, key))


@pytest.mark.parametrize("grouped", [False, True])
def test_special_adr_requires_strict_pre_ex_terms_and_full_prices(case, group, grouped):
    if grouped:
        data, key, row, other, proof = group
        other.update(foreign=True, record_date=str(EX))
        data.foreign[EX, key] = proof
        amounts = (.25, .75)
    else:
        data, key, row, proof = case
        amounts = (1,)
    classify(data, key)
    row.update(foreign=True, special=True, record_date=str(EX))
    book = _book(key)
    evidence = {key: notices(*amounts)}
    end = data.days.index(EX)
    previous = SimpleNamespace(session=book.session, prices={})
    args = (data, end, data.histories(end), book, previous, None)
    control = spin_replay.market(*args, histories=evidence)
    assert history.market(*args, histories=evidence) == control
    result = wealth_v3.advance(book, control[0]).book
    assert not result.pending and len(result.claims) == len(amounts)
    for invalid in ({}, {key: notices(*amounts, publish=EX)}, {key: notices(1.11)}):
        with pytest.raises(PlanningRefused):
            history.market(*args, histories=invalid)
    del proof.adjusted[BEFORE]
    with pytest.raises(PlanningRefused):
        history.market(*args, histories=evidence)


def test_unpriced_group_never_hides_other_active_cash(case):
    data, key, row, _ = case
    row["record_date"] = str(EX)
    classify(data, key)
    other = next(s for s in data.stocks if s != key)
    classify(data, other, "Common Stock")
    asset = data.stocks[other].asset
    ordinary = dict(row, id=str(UUID(int=17)), symbol=asset.ticker, cusip="000000018", foreign=False)
    data.events[EX, other] = [("cash_dividends", ordinary, True)]
    book = _book(key)
    another = _book(other).holdings[0].model_copy(update={"slot": 1})
    book = book.model_copy(update={"holdings": (*book.holdings, another)})
    payment, pending = _market(data, book).events
    assert payment.source == ordinary["id"] and pending.security_id == key
    ordinary["due_bill_on_date"] = str(BEFORE)
    with pytest.raises(PlanningRefused):
        _market(data, book)


def test_payments_with_overlapping_precision_can_never_be_valued(group):
    data, key, first, second, _ = group
    classify(data, key, "Common Stock")
    first["rate"], second["rate"] = D(".50"), D(".499999999999")
    assert len(formation._actions(data, EX, key)) == 2
    with pytest.raises(PlanningRefused) as error:
        _market(data, _book(key))
    assert error.value.reason == "DIVIDEND_IDENTITY_AMBIGUOUS"


def test_split_cannot_claim_a_different_effective_date(case):
    data, key, row, _ = case
    split = dict(id=row["id"], symbol=row["symbol"], cusip=row["cusip"], ex_date=str(EX),
                 old_rate=D(1), new_rate=D(2))
    data.events[EX, key] = [("forward_splits", split, True)]
    assert _market(data, _book(key)).events[0].ratio == 2
    split["effective_date"] = str(BEFORE)
    with pytest.raises(PlanningRefused):
        _market(data, _book(key))


def test_only_a_reviewed_spin_may_bridge_a_break(spin_case, case):
    plan = review_spin.prepare(**spin_case)
    data, book = spin_case["panel"], prior(DAYS[-3])
    with pytest.raises(PlanningRefused):
        _market(data, book)
    end = data.days.index(DAY)
    original = spin_replay.market(data, end, data.histories(end), book,
                                  SimpleNamespace(session=book.session, prices={}), plan)
    assert _market(data, book, plan=plan) == original[0]

    # An unpriced right survives a sale and still conflicts with the child identity.
    panel, key, row, _ = case
    row["record_date"] = str(EX)
    classify(panel, key)
    notice, = _market(panel, _book(key)).events
    child = notice.model_copy(update={"security_id": CHILD, "asset_id": UUID(CHILD), "ex": book.session})
    right = v3_pending.Right(notice=child, shares="2")
    conflict = book.model_copy(update={"pending": (right,), "version": "stocker.wealth-core-v3/2"})
    with pytest.raises(PlanningRefused) as error:
        _market(data, conflict, plan=plan)
    assert error.value.reason == "RC1_SPIN_OWNERSHIP_UNPROVEN"
