"""Unpriced rights follow the original owners, independently of subsequent trades."""

from datetime import date, timedelta
from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch.v3_actions import CashDeal, Claim, Dividend, Split, settle
from stocker_batch.v3_distributions import Conversion, Spin
from stocker_batch.v3_entries import Entry, Holding, Quote
from stocker_batch.v3_pending import Notice, Release, Source
from stocker_batch.wealth_v3 import Book, Market, advance
from test_wealth_v3 import row, start


EX, NEXT, LATER, LAST = (date.fromisoformat(d) for d in ("2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02"))
SID, OTHER = str(UUID(int=10)), str(UUID(int=20))
QUOTE = Quote(raw_open=100, signal_open=100)


def notice(ex=EX, offset=0, confirmed=True):
    sources = tuple(Source(provider_id=UUID(int=i + offset), payable=ex + timedelta(days=15),
                           rate=D(rate), fingerprint=f"{i + offset:064x}")
                    for i, rate in enumerate(("0.30", "0.70"), 1))
    return Notice(security_id=SID, asset_id=UUID(SID), cusip="000000018", ex=ex,
                  sources=sources, prices="a" * 64, confirmed_price=confirmed)


def release(event, **changes):
    fields = dict(security_id=event.security_id, ex=event.ex, origin=event.digest(), proof="b" * 64,
                  per_share=event.total(), known=event.ex)
    return Release(**(fields | changes))


def lot(slot=0, shares="1.25", exiting=False):
    return Holding(slot=slot, security_id=SID, issuer_id=SID, shares=shares, entry_signal=100,
                   peak=100, exit_reason="stop" if exiting else None)


def market(day, *events):
    return Market(session=day, securities={SID: row(SID, 1)}, quotes={SID: QUOTE},
                  signals={SID: 100}, events=events)


def test_frozen_entitlement_survives_sale_and_restart_then_pays_once():
    before = start(cash=0, holdings=(lot(exiting=True), lot(1, "2.75", True)))
    event = notice()
    opening = Market(session=EX, securities={}, events=(event,), quotes={SID: QUOTE})
    result = advance(before, Market.model_validate_json(opening.model_dump_json()))
    assert result == advance(before, opening)
    assert result.sold == before.holdings and not result.book.holdings
    assert result.nav == result.book.cash == D("399.6") and not result.book.claims
    assert result.book.version == "stocker.wealth-core-v3/2"
    right, = result.book.pending
    assert (right.notice, right.shares) == (event, 4)
    restarted = Book.model_validate_json(result.book.model_dump_json())
    carried = advance(restarted, Market(session=NEXT, securities={}))
    assert carried.book.pending == (right,) and carried.nav == result.nav

    confirmed = release(event, known=NEXT)
    close = Market(session=LATER, securities={}, events=(confirmed,))
    posted = advance(carried.book, Market.model_validate_json(close.model_dump_json()))
    assert posted == advance(Book.model_validate_json(carried.book.model_dump_json()), close)
    assert not posted.book.pending and posted.book.cash == result.nav and posted.nav == result.nav + 4
    assert posted.book.claims == (Claim(security_id=SID, source=event.digest(), amount=4,
                                         kind="dividend", remaining=1),)
    paid = advance(posted.book, Market(session=LAST, securities={}))
    assert paid.nav == paid.book.cash == posted.nav and not paid.book.claims
    assert paid.book.version == result.book.version and "pending" not in paid.book.model_dump()
    with pytest.raises(ValueError, match="release"):
        advance(posted.book, Market(session=LAST, securities={}, events=(confirmed,)))


def test_ex_day_admission_earns_nothing_and_preserves_original_serialization():
    before = start(entries=(Entry(slot=0, security_id=SID, issuer_id=SID, intended=500),))
    result = advance(before, market(EX, notice()))
    assert result == advance(before, market(EX)) and result.bought
    assert result.book.version == "stocker.wealth-core-v3/1"
    assert "pending" not in result.book.model_dump() and not result.book.claims


def test_unchanged_shares_after_later_split_and_no_early_funding():
    before = start(cash=0, holdings=(lot(),))
    event = notice()
    recorded = advance(before, market(EX, event))
    assert recorded.nav == 125 and not recorded.book.cash
    split = advance(recorded.book, market(NEXT, Split(security_id=SID, ratio=2)))
    assert split.book.holdings[0].shares == D("2.5")
    assert split.book.pending == recorded.book.pending
    names = {SID: row(SID, 1), OTHER: row(OTHER, 2)}
    close = Market(session=LATER, securities=names, signals={SID: 100}, events=(release(event),))
    recognized = advance(split.book, close)
    assert recognized.nav == D("251.25")
    assert not recognized.book.cash and not recognized.book.entries
    available = advance(recognized.book, Market(session=LAST, securities=names, signals={SID: 100}))
    assert available.book.cash == D("1.25") and available.book.entries[0].security_id == OTHER


def test_distinct_ex_dates_do_not_overwrite_one_another():
    first, second = notice(), notice(NEXT, offset=2)
    before = start(holdings=(lot(),))
    one = advance(before, market(EX, first))
    two = advance(one.book, market(NEXT, second))
    assert [r.notice for r in two.book.pending] == [first, second]
    combined = advance(two.book, market(LATER, release(second), release(first)))
    assert combined == advance(two.book, market(LATER, release(first), release(second)))
    assert [c.source for c in combined.book.claims] == [first.digest(), second.digest()]
    assert not combined.book.pending
    with pytest.raises(ValueError, match="source"):
        advance(one.book, market(NEXT, notice(NEXT)))


@pytest.mark.parametrize("change", [
    {"security_id": OTHER}, {"origin": "f"*64}, {"per_share": D("0.3")}, {"ex": NEXT},
    {"known": NEXT}, {"known": LAST},
])
def test_never_partially_recognize_or_anticipate_an_unverified_release(change):
    event = notice()
    prior = advance(start(holdings=(lot(),)), market(EX, event)).book
    with pytest.raises(ValueError, match="release"):
        advance(prior, market(NEXT, release(event, **change)))


def test_ambiguous_price_cannot_be_released_and_pending_cannot_be_downgraded():
    event = notice(confirmed=False)
    prior = advance(start(holdings=(lot(),)), market(EX, event)).book
    assert prior.pending and not prior.claims
    with pytest.raises(ValueError, match="release"):
        advance(prior, market(NEXT, release(event)))
    payload = prior.model_dump()
    with pytest.raises(ValueError):
        Book.model_validate(payload | {"version": "stocker.wealth-core-v3/1"})
    with pytest.raises(ValueError):
        Book.model_validate(payload | {"pending": payload["pending"] * 2})
    with pytest.raises(ValueError):
        Book.model_validate(payload | {"session": "2026-11-25"})


@pytest.mark.parametrize("extra", [
    notice(), notice(NEXT), Split(security_id=SID, ratio=2), CashDeal(security_id=SID, cash_per_share=2),
    Dividend(security_id=SID, source="another", per_share=1),
    Conversion(security_id=OTHER, delivered=SID, ratio=1, source_scale=1, issuer_id=SID),
    Spin(security_id=OTHER, child=SID, ratio=1),
])
def test_refuse_conflicting_effective_events(extra):
    with pytest.raises(ValueError, match="pending dividend"):
        advance(start(holdings=(lot(),)), market(EX, notice(), extra))


def test_no_duplicate_recognition_or_direct_settlement():
    event = notice()
    original, price = start(holdings=(lot(),)), release(event)
    prior = advance(original, market(EX, event)).book
    for item in (event, price):
        with pytest.raises(ValueError, match="dated shadow book"):
            settle((lot(),), (), (item,))
    with pytest.raises(ValueError, match="release"):
        advance(prior, market(NEXT, price, price))
    for source in (event.digest(), str(event.sources[0].provider_id)):
        other = Dividend(security_id=SID, source=source, per_share=1)
        with pytest.raises(ValueError, match="source"):
            advance(prior, market(NEXT, price, other))
