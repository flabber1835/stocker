"""Same dated rows and witnesses through three separate application boundaries."""

from hashlib import sha256
from types import SimpleNamespace

import pytest

from stocker_batch import rc1_auto_review, rc1_backtest, rc1_formation, rc1_pending_prices, v3_feed
from stocker_batch.planning import PlanningRefused
from test_rc1_formation_dividends import BEFORE, CASH, EX, case
from test_review_dividends import classify
from test_v3_feed import feed


def listing(stock, code):
    return v3_feed.Listing(session=str(EX), asset_id=stock.asset.asset_id,
                           ticker=stock.asset.ticker, issuer_id=f"SID:{stock.asset.asset_id}", cusip=code)


def closes(panel):
    # Exercise actual formation and checkpoint restoration, including portfolio effects.
    report = rc1_formation.replay(panel, CASH)
    for frame, saved in zip(rc1_backtest.sessions(panel, CASH, restart=True), report["trail"], strict=True):
        assert str(frame.market.session) == saved["session"]
        assert sha256(frame.current.book.model_dump_json().encode()).hexdigest() == saved["book"]
    assert frame.current.book.model_dump(mode="json") == report["book"]
    return frame


def daily_notice(data, key, row, prices):
    stock = data.stocks[key]
    ticker = stock.asset.ticker
    pair = rc1_pending_prices.capture(ticker, (BEFORE, EX), {ticker: prices.raw}, {ticker: prices.adjusted})

    def session(day):
        raw, signal = stock.opens[day]
        quote = SimpleNamespace(raw_open=raw, signal_open=signal, bars=(stock.bars[data.days.index(day)],))
        return SimpleNamespace(sessions=(day,), equities={ticker: quote})

    item = listing(stock, row["cusip"])
    entry = SimpleNamespace(decision=data.classifications[item.asset_id])
    catalog = SimpleNamespace(session=EX, entries={item.asset_id: entry})
    sealed = SimpleNamespace(groups={"cash_dividends": [row]})
    pending = rc1_auto_review._pending(EX, {key: item}, catalog, sealed)
    return rc1_pending_prices.notice(key, item, pending[key], pair, session(BEFORE), session(EX))


def test_identical_unpriced_notice_including_decimal_evidence_and_source(case):
    data, key, row, prices = case
    classify(data, key)
    row.update(record_date=str(EX), process_date=str(EX))
    daily = daily_notice(data, key, row, prices)
    frame = closes(data)
    event, = frame.market.events
    right, = frame.current.book.pending
    assert right.notice.digest() == event.digest() == daily.digest()
    assert daily.confirmed_price and daily.sources[0].rate == row["rate"]
    assert not frame.current.book.claims and frame.current.book.cash == frame.prior.cash


def test_identical_ordinary_distribution(case):
    data, key, row, _ = case
    classify(data, key, "Common Stock")
    row.update(foreign=False, process_date=str(EX))
    directory = {key: listing(data.stocks[key], row["cusip"])}
    item, = v3_feed.observe(feed(cash_dividends=[row]), EX, directory)
    frame = closes(data)
    assert frame.market.events == (item.event,)
    assert item.payable == EX and not frame.current.book.pending
    claim, = frame.current.book.claims
    assert claim.source == row["id"] and claim.amount > 0


def test_shared_refusal_of_contradictory_effective_date(case):
    data, key, row, prices = case
    classify(data, key)
    row.update(record_date=str(EX), process_date=str(EX), effective_date=str(BEFORE))
    with pytest.raises(PlanningRefused):
        daily_notice(data, key, row, prices)
    with pytest.raises(PlanningRefused):
        rc1_formation.replay(data, CASH)
    with pytest.raises(PlanningRefused):
        list(rc1_backtest.sessions(data, CASH))
