from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch import v3_feed
from stocker_batch.planning import PlanningRefused
from stocker_batch.v3_distributions import Conversion
from stocker_batch.v3_posting import Delivery, Movement, Posting
from test_v3_feed import ID, feed, listing
from test_v3_posting import ACCOUNT, cycle


def exchange(c, mixed=True):
    sid, source = next(iter(c.directory().items()))
    dest = next(s for s in c.securities if s not in c.directory())
    target = listing(c.day, ticker=dest, issuer_id=c.securities[dest]["issuer_id"],
                     asset_id=UUID(int=int(dest[1:]) + 1), cusip=dest.zfill(9))
    record = dict(id=ID, effective_date=str(c.day), process_date=str(c.day), acquiree_symbol=sid,
                  acquiree_cusip=source.cusip, acquirer_symbol=dest, acquirer_cusip=target.cusip,
                  acquirer_rate=D(1), acquiree_rate=D(2 if mixed else 1))
    if mixed:
        record["cash_rate"] = D(5)
    terms = Conversion(security_id=sid, delivered=dest, issuer_id=target.issuer_id, source_scale="1",
                       ratio=".5" if mixed else "1", cash_per_share="5" if mixed else None,
                       residual_price="100")
    review = v3_feed.ReviewedDeal(effective=str(c.day), reference="verified exchange",
                                  terms=terms, successor=target)
    move = Movement(status="confirmed", account=ACCOUNT, action_id=ID, security_id=sid,
                    session=str(c.day), before="25", after="0",
                    delivery=Delivery(security_id=dest, shares="12" if mixed else "25"))
    return record, review, move


def test_mixed_requires_exact_delivery_and_books_cash_once_on_posting(cycle):
    c = cycle
    row, review, move = exchange(c)
    sid, dest = move.security_id, move.delivery.security_id
    market = feed(stock_and_cash_mergers=[row])
    def stage(receipt=move, deal=review):
        return c.stage(market, movements=(receipt,), reviews=(deal,))
    for change in (None, Delivery(security_id=dest, shares="12.5"), Delivery(security_id=sid, shares="12")):
        with pytest.raises(PlanningRefused):
            stage(move.model_copy(update={"delivery": change}))
    with pytest.raises(PlanningRefused):
        stage(deal=review.model_copy(update={"terms": review.terms.model_copy(update={"residual_price": None})}))
    assert c.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id=%s", (sid,)).fetchone() == (25,)
    assert c.db.execute("SELECT count(*) FROM stocker_sim.claims").fetchone() == (0,)
    market._get_json.reset_mock()
    events = stage()
    assert events == (review.terms,) and stage() == events
    with pytest.raises(PlanningRefused):
        stage(move.model_copy(update={"delivery": None}))
    assert market._get_json.call_count == 1
    assert c.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id=%s", (sid,)).fetchone() == (0,)
    assert c.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id=%s", (dest,)).fetchone() == (12,)
    assert c.cash() == 0 and c.open()["status"] == "no_trade"
    c.securities[dest]["ticker"] = "DIFFERENT"
    with pytest.raises(PlanningRefused):
        c.advance(events)
    c.securities[dest]["ticker"] = dest
    c.advance(events)
    assert sid not in c.directory() and dest in c.directory()
    credit = Posting(status="posted", account=ACCOUNT, action_id=ID, activity_id="settled",
                     security_id=sid, session=str(c.day), amount="175", balance="175")
    assert c.stage(feed(), (credit,)) == ()
    assert c.stage(feed(), (credit,)) == ()
    assert c.cash() == 175


def test_stock_delivery_preserves_whole_shares_and_rejects_ambiguous_terms(cycle):
    c = cycle
    row, review, move = exchange(c, mixed=False)
    for changes in (dict(acquirer_cusip="123456789"), dict(acquirer_rate=D("2")),
                    dict(acquirer_symbol="OTHER"), dict(cash_rate=D("1"))):
        with pytest.raises(PlanningRefused):
            c.stage(feed(stock_mergers=[row | changes]), movements=(move,), reviews=(review,))
    overlapping = review.terms.model_copy(update={"delivered": move.security_id})
    with pytest.raises(PlanningRefused):
        c.stage(feed(stock_mergers=[row]), movements=(move,), reviews=(review.model_copy(update={"terms": overlapping}),))
    events = c.stage(feed(stock_mergers=[row]), movements=(move,), reviews=(review,))
    assert c.db.execute("SELECT count(*) FROM stocker_sim.claims").fetchone() == (0,)
    assert c.open()["status"] == "no_trade"
    c.advance(events)
    assert move.delivery.security_id in c.directory()


def test_round_half_up_on_actual_shares_without_creating_a_residual_claim(cycle):
    c = cycle
    row, review, move = exchange(c, mixed=False)
    terms = review.terms.model_copy(update={"ratio": D("0.5"), "rounding": "half_up", "residual_price": None})
    deal = review.model_copy(update={"terms": terms})
    market = feed(stock_mergers=[dict(row, acquiree_rate=D(2))])
    def stage(qty):
        delivery = Delivery(security_id=terms.delivered, shares=qty)
        receipt = move.model_copy(update={"delivery": delivery})
        return c.stage(market, movements=(receipt,), reviews=(deal,))
    with pytest.raises(PlanningRefused):
        stage("12")
    events = stage("13")
    assert c.open()["status"] == "no_trade"
    c.advance(events)
    assert c.db.execute("SELECT count(*) FROM stocker_sim.claims").fetchone() == (0,)
    assert c.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id=%s",
                        (terms.delivered,)).fetchone() == (13,)
    # The shadow lot is just below 25 shares, so only the account rounds up.
    held = c.result["plan"]["shadow_book"]["holdings"]
    assert [D(h["shares"]) for h in held if h["security_id"] == terms.delivered] == [12]
