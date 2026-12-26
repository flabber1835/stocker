"""Three consecutive PAPER sessions in a disposable journal with a broker double."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime
from decimal import Decimal as D

import pytest

from stocker_batch import paper_coordination, paper_morning, rc1_approval, testudo_band, testudo_engine
from stocker_batch import testudo_source, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import closing_calendar
from test_rc1_approval import journal
from test_rc1_opening_cash import postings
from test_testudo import inputs, position
from test_testudo_engine import setup


def _close(original, step, date, parent):
    calendar = closing_calendar(date)
    opening = calendar.next_session(date).date()
    portfolio = position("AB")
    axis = calendar.sessions_window(date, -4).date
    history = tuple(row.model_copy(update={"session": str(day)})
                    for row, day in zip(original.state.portfolio.book.history, axis, strict=True))
    lots = tuple(h.model_copy(update={"age": h.age + step}) for h in portfolio.book.holdings)
    book = portfolio.book.model_copy(update=dict(history=history, session=date, holdings=lots))
    prices = {"A": 300 if step == 1 else 100, "B": 100}
    market = inputs(prices, session=str(date))
    marks = {s: mark.model_copy(update=dict(session=date, raw_close=D(prices.get(s, 100))))
             for s, mark in original.marks.items() if s in ("A", "B", "BIL")}
    market = market.model_copy(update=dict(securities={
        s: row.model_copy(update={"ticker": marks[s].symbol}) for s, row in market.securities.items()}))
    nav = D(10 * sum(prices.values()))
    band = testudo_band.propose(book, market.securities, nav, portfolio.elapsed)
    portfolio = portfolio.model_copy(update=dict(book=book, band=band))
    prior = original.state
    signals = prior.signals.model_copy(update=dict(session=date, navs=(float(nav),) * 40))
    ck = replace(prior.decision.checkpoint, session=date, closes=portfolio.elapsed + 1, recovering=step == 2)
    decision = replace(prior.decision, checkpoint=ck, next_open=opening, target=D(0 if step == 2 else ".55"))
    state = prior.model_copy(update=dict(portfolio=portfolio, signals=signals, peak=nav, decision=decision))
    return replace(original, source=replace(original.source, tip=str(step + 3)*64), parent=parent,
                   receipt=str(step + 6)*64, state=state, market=market, marks=marks, nav=nav)


def test_first_then_rebalance_then_defensive(journal, monkeypatch):
    broker, mandate = setup(monkeypatch)
    with testudo_source.locked(mandate.source, mandate.first) as original:
        close = original
    history = {}
    request = broker.request

    def prices(path, **kwargs):
        result = request(path, **kwargs)
        if path == "/v2/clock":
            result["next_close"] = closing_calendar(broker.session).session_close(broker.session).isoformat()
        broker.cash = round(broker.cash, 2)
        return result

    def run():
        return testudo_engine.opening(journal, broker, mandate, lambda _: mandate)

    monkeypatch.setattr(broker, "request", prices)
    monkeypatch.setattr(v3_broker, "activity_history", lambda _, day: ([], history.get(day, ())))
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(broker.timestamp))
    monkeypatch.setattr(testudo_source, "locked", lambda *_: nullcontext(close))
    date = original.state.signals.session
    for step, expected in enumerate((["AAA", "BBB", "BIL"], ["AAA", "BBB"], ["AAA", "BBB", "BIL"])):
        close = _close(original, step, date, close.source.tip if step else original.parent)
        mandate = replace(mandate, source=close.source)
        date = broker.session = close.state.decision.next_open
        broker.timestamp = f"{date}T09:32:00-05:00"
        broker.last_equity = str(broker.cash + sum(q * 100 for q in broker.held.values()))
        before = len(broker.accepted)
        if step:
            for field in ("origin", "candidate"):
                old = mandate
                mandate = replace(mandate, source=replace(close.source, **{field: "0"*64}))
                with monkeypatch.context() as wrong:
                    changed_close = replace(close, source=mandate.source)
                    wrong.setattr(testudo_source, "locked", lambda *_: nullcontext(changed_close))
                    with pytest.raises(PaperReadBlocked, match="TESTUDO_OPENING_INVENTORY_UNPROVEN"):
                        run()
                mandate = old
            with monkeypatch.context() as changed:
                seen = replace(broker.snapshot(), activity=v3_broker.capture(date, postings(date)))
                changed.setattr(v3_broker, "observe", lambda *a, **k: seen)
                with pytest.raises(PaperReadBlocked):
                    run()
            with monkeypatch.context() as wrong:
                wrong.setattr(testudo_source, "locked", lambda *_: nullcontext(replace(close, parent="0"*64)))
                with pytest.raises(PaperReadBlocked, match="TESTUDO_OPENING_INVENTORY_UNPROVEN"):
                    run()
                assert not paper_coordination.find_session_approval(journal, broker.account_id, date)
                assert len(broker.accepted) == before
        assert run() == dict(status="verified", opening=str(date), filled=len(expected))
        assert run() == dict(status="existing")
        orders = list(broker.accepted.values())[before:]
        assert [row["symbol"] for row in orders] == expected
        if step == 1:
            assert [row["side"] for row in orders] == ["sell", "buy"]
        history[date] = broker.snapshot().activity
    assert set(broker.held) == {"BIL"} and not rc1_approval.pending(journal)
