from datetime import date
from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch import v3_feed
from stocker_batch.planning import PlanningRefused
from stocker_batch.v3_posting import Movement
from test_v3_feed import DAY, ID, feed, listing
from test_v3_posting import ACCOUNT, cycle


def quantity(c, sid):
    return c.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id=%s", (sid,)).fetchone()[0]


def test_exact_three_for_two_once_across_open_and_close(cycle):
    c = cycle
    sid, item = next(iter(c.directory().items()))
    split = dict(id=ID, symbol=item.ticker, cusip=item.cusip, ex_date=str(c.day),
                 process_date=str(c.day), old_rate=D("2"), new_rate=D("3"))
    market = feed(forward_splits=[split])
    receipt = Movement(status="confirmed", action_id=ID, account=ACCOUNT, security_id=sid,
                       session=str(c.day), before="25", after="37.5")
    for wrong in ((), (receipt, receipt),
                  (receipt.model_copy(update={"action_id": UUID(int=71)}),),
                  (receipt.model_copy(update={"before": D(26)}),),
                  (receipt.model_copy(update={"after": D(37)}),)):
        with pytest.raises(PlanningRefused):
            c.stage(market, movements=wrong)
        assert quantity(c, sid) == 25
    market._get_json.reset_mock()
    prior = next(lot for lot in c.result["plan"]["shadow_book"]["holdings"] if lot["security_id"] == sid)
    events = c.stage(market, movements=(receipt,))
    assert c.open()["status"] == "no_trade"
    assert c.stage(market, movements=(receipt,)) == events
    assert market._get_json.call_count == 1
    assert quantity(c, sid) == D("37.5") and c.cash() == 0
    with pytest.raises(PlanningRefused):
        c.advance(())
    c.advance(events)
    new = next(lot for lot in c.result["plan"]["shadow_book"]["holdings"] if lot["security_id"] == sid)
    assert D(new["shares"]) == D(prior["shares"]) * D("1.5")
    assert new["peak"] == prior["peak"]
    again = dict(split, ex_date=str(c.day), process_date=str(c.day))
    with pytest.raises(PlanningRefused):
        c.stage(feed(forward_splits=[again]), movements=(receipt.model_copy(
            update={"session": c.day, "before": D("37.5"), "after": D("56.25")}),))
    assert quantity(c, sid) == D("37.5")


def test_reverse_with_stable_identity_only():
    row = dict(id=ID, symbol="XY", old_cusip="123456789", new_cusip="123456789", new_symbol="XY",
               ex_date=str(DAY), process_date=str(DAY), old_rate=D("4"), new_rate=D("1"))
    def read(**change):
        return v3_feed.observe(feed(reverse_splits=[row | change]), DAY, {"stable": listing()})
    assert read()[0].event.ratio == D(".25")
    for bad in (dict(new_symbol="OTHER"), dict(new_cusip="111111111"), dict(old_rate=D(3)),
                dict(acquirer_cusip="111111111"), dict(source_cusip="111111111"),
                dict(new_rate=D(10)), dict(new_rate=D(0)), dict(new_rate=D("NaN"))):
        with pytest.raises(PlanningRefused):
            read(**bad)
    with pytest.raises(ValueError):
        Movement(status="confirmed", action_id=ID, account=ACCOUNT, security_id="XY",
                 session=str(DAY), before="0.000000001", after="0.00000000025")


def test_reviewed_reverse_split_links_both_identifiers_and_replays_once(cycle):
    c = cycle
    directory = c.directory()
    sid, prior = next(iter(directory.items()))
    old = prior.model_copy(update={"session": date(2026, 7, 21)})
    current = prior.model_copy(update={"cusip": "123456789", "asset_id": UUID(int=501)})
    directory[sid] = current
    row = dict(id=ID, symbol=sid, old_cusip=prior.cusip, new_cusip=current.cusip,
               ex_date=str(c.day), process_date=str(c.day), old_rate=D(10), new_rate=D(1))
    review = v3_feed.SplitChange(security_id=sid, previous=old, current=current, provider_id=ID,
                                 ratio="0.1", reference="Dated reverse split terms")
    move = Movement(status="confirmed", action_id=ID, account=ACCOUNT, security_id=sid,
                    session=str(c.day), before="25", after="2.5")
    market = feed(reverse_splits=[row])

    def stage(source=market, changes=(review,), listing=current, movements=(move,)):
        return c.stage(source, directory=directory | {sid: listing}, split_changes=changes, movements=movements)

    with pytest.raises(PlanningRefused):
        stage(changes=())
    for patch in (dict(asset_id=UUID(int=900)), dict(cusip="999999999"), dict(session=DAY)):
        with pytest.raises(PlanningRefused):
            stage(changes=(review.model_copy(update={"previous": old.model_copy(update=patch)}),))
    other = next(item for key, item in directory.items() if key != sid)
    for patch in (dict(asset_id=other.asset_id), dict(cusip=other.cusip)):
        reused = current.model_copy(update=patch)
        with pytest.raises(PlanningRefused, match="prepared"):
            stage(listing=reused, changes=(review.model_copy(update={"current": reused}),))
    market._get_json.assert_not_called()
    for change in (dict(new_cusip="222222222"), dict(old_cusip="333333333"), dict(new_symbol="OTHER"),
                   dict(id=str(UUID(int=99))), dict(old_rate=D(5)), dict(effective_date=str(DAY))):
        with pytest.raises(PlanningRefused):
            stage(feed(reverse_splits=[row | change]))
    with pytest.raises(PlanningRefused):
        stage(changes=(review, review))
    for patch in (dict(reference=" "), dict(current=prior), dict(ratio=D("0.2")), dict(provider_id=UUID(int=99))):
        with pytest.raises(PlanningRefused):
            stage(changes=(review.model_copy(update=patch),))
    with pytest.raises(PlanningRefused):
        stage(listing=current.model_copy(update={"asset_id": UUID(int=900)}))
    with pytest.raises(PlanningRefused):
        stage(feed(), movements=())
    with pytest.raises(PlanningRefused):
        stage(movements=(move.model_copy(update={"after": D(2)}),))
    assert quantity(c, sid) == 25
    market._get_json.reset_mock()
    events = stage()
    assert events[0].ratio == D("0.1") and stage() == events
    for changed in ((), (review.model_copy(update={"reference": "replacement"}),)):
        with pytest.raises(PlanningRefused):
            stage(changes=changed)
    assert market._get_json.call_count == 1
    assert quantity(c, sid) == D("2.5") and c.cash() == 0
    assert c.open()["status"] == "no_trade"
    c.advance(events)
    with pytest.raises(PlanningRefused):
        c.stage(feed())
    assert c.stage(feed(), directory=c.directory() | {sid: current.model_copy(update={"session": c.day})}) == ()
    assert quantity(c, sid) == D("2.5")
