"""Compare every completed decision and exercise the historical boundary."""

from dataclasses import replace
from hashlib import sha256
from uuid import UUID

import pytest

from stocker_batch import rc1_backtest, rc1_formation
from stocker_batch.planning import PlanningRefused, decimal_text
from test_rc1_formation import CASH, DAYS, D, panel
from test_rc1_formation_dividends import case, EX
from test_review_dividends import classify, notices


def test_controller_memory_and_every_book_match_over_the_full_warmup():
    data = panel(crash=6)
    expected = rc1_formation.replay(data, CASH)
    for index, (frame, saved) in enumerate(zip(
            rc1_backtest.sessions(data, CASH, restart=True), expected["trail"], strict=True), 299):
        assert frame.index == index and frame.market.session == DAYS[index]
        assert str(frame.decision.next_open) == saved["opening"]
        assert decimal_text(frame.decision.target) == saved["exposure"]
        assert decimal_text(frame.peak) == saved["peak"]
        assert frame.observation.model_dump(mode="json") == saved["observation"]
        assert sha256(frame.current.book.model_dump_json().encode()).hexdigest() == saved["book"]
    assert frame.state.model_dump(mode="json") == expected["measurements"]
    assert frame.current.book.model_dump(mode="json") == expected["book"]


def test_depositary_evidence_affects_only_the_dated_close(case):
    data, key, row, _ = case
    classify(data, key)
    row.update(record_date=str(EX))
    unknown = rc1_backtest.sessions(data, CASH)
    verified = rc1_backtest.sessions(data, CASH, histories={key: notices(1)}, restart=True)
    for left, right in zip(unknown, verified, strict=True):
        if left.market.session < EX:
            assert left == right
    assert left.market.session == EX and left.prior == right.prior
    pending, = left.current.book.pending
    assert pending.notice.security_id == key and not right.current.book.pending
    assert left.current.nav < right.current.nav


def test_shorter_backtest_stops_before_any_later_observation():
    data = panel()
    days = DAYS[:301]
    short = replace(data, days=days, spy={d: data.spy[d] for d in days},
                    stocks={k: replace(s, bars=s.bars[:301]) for k, s in data.stocks.items()})
    first, second = rc1_backtest.sessions(short, CASH)
    assert first.index == 299 and second.index == 300
    assert second.prior == first.current.book and second.current.bought
    with pytest.raises(PlanningRefused):
        rc1_formation.replay(short, CASH)


@pytest.mark.parametrize("fault", ["gap", "short", "bar", "id", "zero", "symbol", "spy", "event", "cash"])
def test_invalid_panel_cannot_emit_even_one_decision(fault):
    data = panel()
    key, other = list(data.stocks)[:2]
    stock = data.stocks[key]
    cash = CASH
    if fault == "gap":
        data = replace(data, days=(*DAYS[:330], DAYS[329], *DAYS[331:]))
    elif fault == "short":
        data = replace(data, days=DAYS[:299])
    elif fault == "bar":
        data.stocks[key] = replace(stock, bars=(*stock.bars[:-1], stock.bars[-2]))
    elif fault == "id":
        data.stocks["wrong"] = data.stocks.pop(key)
    elif fault == "zero":
        data.stocks.pop(key)
        asset = stock.asset.model_copy(update={"asset_id": UUID(int=0)})
        data.stocks[str(asset.asset_id)] = replace(stock, asset=asset)
    elif fault == "symbol":
        asset = stock.asset.model_copy(update={"ticker": data.stocks[other].asset.ticker})
        data.stocks[key] = replace(stock, asset=asset)
    elif fault == "spy":
        del data.spy[DAYS[-1]]
    elif fault == "event":
        data.events[EX, "unknown"] = []
    else:
        cash = D("NaN")
    with pytest.raises(PlanningRefused):
        next(rc1_backtest.sessions(data, cash))
