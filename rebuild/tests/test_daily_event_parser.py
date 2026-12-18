"""Shared interpretation after daily scope resolution, before any posting."""

from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch import rc1_event_parser, v3_feed
from stocker_batch.planning import PlanningRefused
from test_auto_pending import FOREIGN, OTHER, PREVIOUS, publish as publish
from test_rc1_auto_review import _actions
from test_v3_feed import CASH, DAY, ID, feed, listing
from test_v3_feed_mergers import deal


SECOND = dict(CASH, id=str(UUID(int=12)), rate=D("0.5701"))


def read(*rows, **kwargs):
    return v3_feed.observe(feed(cash_dividends=list(rows)), DAY, {"first": listing()},
                           allow_groups=True, **kwargs)


def test_same_payable_overlapping_rates_stop_both_ordinary_review_paths():
    with pytest.raises(PlanningRefused):
        read(CASH, SECOND)
    with pytest.raises(PlanningRefused):
        _actions([CASH, SECOND], [SECOND, CASH])
    separate = dict(SECOND, payable_date="2026-12-30")
    terms = read(separate, CASH)
    assert [str(item.provider_id) for item in terms] == [ID, separate["id"]]
    assert [str(item.payable) for item in terms] == [CASH["payable_date"], separate["payable_date"]]
    assert v3_feed.ordinary_terms(terms)["first"] == _actions([CASH, separate], [separate, CASH])["id"]


def test_unpriced_overlap_preserves_all_sources_without_promoting_estimates(publish):
    more = dict(FOREIGN, id=str(UUID(int=1)), rate=D("0.5701"))
    review = publish([FOREIGN, more, OTHER], independent=[more, OTHER, FOREIGN])
    notice, = review.pending
    assert not notice.confirmed_price and not review.releases
    assert [s.provider_id for s in notice.sources] == [UUID(more["id"]), UUID(FOREIGN["id"])]
    assert set(review.ordinary) == {"other"}
    terms = v3_feed.reviewed(feed(cash_dividends=[OTHER, more, FOREIGN]), DAY, review)
    assert [str(t.provider_id) for t in terms] == [OTHER["id"]]


def test_a_review_must_match_its_own_group_even_if_security_and_id_agree():
    today = listing()
    merger, approval = deal("first", today.ticker, today.cusip, DAY)
    change = v3_feed.SplitChange(security_id="first", provider_id=ID, ratio="0.5", current=today,
                                 previous=listing(PREVIOUS, cusip="000000018"), reference="independent")
    with pytest.raises(PlanningRefused):
        read(reviews=(approval,))
    with pytest.raises(PlanningRefused):
        read(split_changes=(change,))
    with pytest.raises(PlanningRefused):
        read(CASH, reviews=(approval,))
    with pytest.raises(PlanningRefused):
        read(CASH, split_changes=(change,))
    with pytest.raises(PlanningRefused):
        v3_feed.observe(feed(cash_mergers=[merger]), DAY, {"first": today},
                        reviews=(approval,), split_changes=(change,))


def test_each_effective_security_uses_one_complete_parsed_group(monkeypatch):
    calls = []
    parse = rc1_event_parser.parse

    def inspect(sid, session, item, records, **kwargs):
        group = parse(sid, session, item, records, **kwargs)
        calls.append((sid, group.kind, len(group.rows)))
        return group

    monkeypatch.setattr(rc1_event_parser, "parse", inspect)
    first = listing()
    second = listing(asset_id=UUID(int=2), ticker="XZ", cusip="000000026")
    third = listing(asset_id=UUID(int=3), ticker="XA", cusip="000000034")
    merger, approval = deal("second", second.ticker, second.cusip, DAY)
    split = dict(id=str(UUID(int=14)), symbol=third.ticker, cusip=third.cusip, ex_date=str(DAY),
                 process_date=str(DAY), old_rate=D(2), new_rate=D(3))
    actions = feed(cash_mergers=[dict(merger, id=str(UUID(int=13)))], forward_splits=[split],
                   cash_dividends=[dict(SECOND, rate=D("0.12")), CASH])
    terms = v3_feed.observe(actions, DAY, {"third": third, "first": first, "second": second},
                            reviews=(approval,), allow_groups=True)
    assert sorted(calls) == [("first", "cash_dividends", 2), ("second", "cash_mergers", 1),
                             ("third", "forward_splits", 1)]
    assert [t.provider_id.int for t in terms] == [7, 12, 13, 14]
    assert terms[2].event == approval.terms and terms[3].event.ratio == D("1.5")
