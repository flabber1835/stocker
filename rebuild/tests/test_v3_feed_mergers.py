from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch import v3_feed
from stocker_batch.planning import PlanningRefused
from stocker_batch.v3_actions import CashDeal
from stocker_batch.v3_posting import Movement, Posting
from test_v3_feed import DAY, ID, feed, listing
from test_v3_posting import ACCOUNT, cycle


def deal(sid, ticker, cusip, day):
    record = dict(id=ID, acquiree_symbol=ticker, acquiree_cusip=cusip, rate=D("53"),
                  effective_date=str(day), process_date=str(day))
    review = v3_feed.ReviewedDeal(reference="verified terms", effective=str(day),
                                  terms=CashDeal(security_id=sid, cash_per_share="53"))
    return record, review


def test_require_independent_terms_and_unique_effective_session():
    item = listing()
    row, review = deal("stable", item.ticker, item.cusip, DAY)
    def check(rows, terms=(review,)):
        return v3_feed.observe(feed(cash_mergers=rows), DAY, {"stable": item}, terms)
    assert check([row])[0].event == review.terms
    with pytest.raises(PlanningRefused):
        v3_feed.observe(feed(cash_mergers=[row], stock_mergers=[
            dict(row, id=str(UUID(int=45)), effective_date="2026-11-25")
        ]), DAY, {"stable": item}, (review,))
    for changes in (dict(rate=D("54")), dict(acquiree_cusip="777777777"), dict(acquiree_symbol="DIFFERENT"),
                    dict(effective_date="2026-11-25"), dict(currency="CAD")):
        with pytest.raises(PlanningRefused):
            check([row | changes])
    with pytest.raises(PlanningRefused):
        check([row], ())
    with pytest.raises(PlanningRefused):
        check([])
    with pytest.raises(PlanningRefused):
        check([row, dict(row, id=str(UUID(int=55)), effective_date="2026-11-25")])


def test_cash_merger_consumes_holding_without_order_and_awaits_real_posting(cycle):
    c = cycle
    sid, listing = next(iter(c.directory().items()))
    row, review = deal(sid, listing.ticker, listing.cusip, c.day)
    market = feed(cash_mergers=[dict(row, payable_date="2026-07-23")])
    receipt = Movement(status="confirmed", action_id=ID, account=ACCOUNT, security_id=sid,
                       session=str(c.day), before="25", after="0")
    with pytest.raises(PlanningRefused):
        c.stage(market, movements=(receipt.model_copy(update={"after": D(".01")}),), reviews=(review,))
    credit = Posting(status="posted", action_id=ID, activity_id="merger", account=ACCOUNT,
                     security_id=sid, session=str(c.day), amount="1325", balance="1325")
    with pytest.raises(PlanningRefused):
        c.stage(market, (credit,), movements=(receipt,), reviews=(review,))
    assert c.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id=%s", (sid,)).fetchone() == (25,)
    events = c.stage(market, movements=(receipt,), reviews=(review,))
    assert events == (review.terms,)
    # Reopen a journal from before stock deliveries were introduced.
    c.db.execute("""
        UPDATE stocker_sim.opening_actions
        SET evidence = (evidence #- '{reviews,0,successor}' #- '{movements,0,delivery}') - 'successors'
        WHERE plan_request_id = %s
    """, (c.result["request_id"],))
    market._get_json.reset_mock()
    assert c.stage(market, movements=(receipt,), reviews=(review,)) == events
    market._get_json.assert_not_called()
    assert c.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id=%s", (sid,)).fetchone() == (0,)
    assert c.cash() == 0
    assert c.open()["status"] == "no_trade"
    c.advance(events)
    assert sid not in c.directory()
    posted = credit.model_copy(update={"session": c.day})
    assert c.stage(feed(), (posted,)) == ()
    assert c.stage(feed(), (posted,)) == ()
    assert c.cash() == D("1325")
    assert c.db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)


def test_dividend_rounding_cannot_release_merger_proceeds(cycle):
    c = cycle
    sid, listing = next(iter(c.directory().items()))
    row, review = deal(sid, listing.ticker, listing.cusip, c.day)
    row["rate"] = D("53.0003")
    terms = CashDeal(security_id=sid, cash_per_share=row["rate"])
    receipt = Movement(status="confirmed", action_id=ID, account=ACCOUNT, security_id=sid,
                       session=str(c.day), before="25", after="0")
    payment = Posting(status="posted", action_id=ID, activity_id="merger", account=ACCOUNT,
                      security_id=sid, session=str(c.day), amount="1325.01", balance="1325.01")
    with pytest.raises(PlanningRefused):
        c.stage(feed(cash_mergers=[row]), (payment,), movements=(receipt,),
                reviews=(review.model_copy(update={"terms": terms}),))
    assert c.cash() == 0
    assert c.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id=%s", (sid,)).fetchone() == (25,)
