from decimal import Decimal as D

import pytest

from stocker_batch.ranking import RankedSecurity
from stocker_batch.v3_actions import CashDeal, Dividend, TerminalNotice
from stocker_batch.v3_choice import Preference
from stocker_batch.v3_distributions import Conversion
from stocker_batch.v3_entries import Entry, Holding, Quote
from stocker_batch.wealth_v3 import Book, Market, Miss, advance


def row(sid, score, raw=100):
    return RankedSecurity(ticker=sid, issuer_id=sid, raw_close=raw,
                          signals=dict(momentum=1, recent=0, volatility=1, score=score))


def start(**updates):
    return Book(**{"session": "2026-11-25", "cash": "10000", "initialized": True,
                   "formation_started": True, **updates})


def pending():
    return Entry(slot=0, security_id="X", issuer_id="X", intended=500)


def test_notice_cancels_pending_buy_and_prevents_reselection_after_restart():
    prior = start(entries=(pending(),))
    day = Market(session="2026-11-27", securities={"X": row("X", 10), "Y": row("Y", 1)},
                 events=(TerminalNotice(security_id="X"),),
                 quotes={"X": Quote(raw_open=100, signal_open=100)}, signals={"X": 100})
    result = advance(prior, Market.model_validate_json(day.model_dump_json()))
    assert result.cancelled == (pending(),) and not result.bought
    assert result.book.cash == prior.cash and not result.book.preference
    assert result.book.history[-1].order == ("X", "Y")
    assert [e.security_id for e in result.book.entries] == ["Y"]
    restart = Book.model_validate_json(result.book.model_dump_json())
    monday = Market(session="2026-11-30", securities=day.securities,
                    quotes={"Y": Quote(raw_open=100, signal_open=100)}, signals={"Y": 100},
                    events=(CashDeal(security_id="X", cash_per_share=50),))
    next_day = advance(restart, monday)
    assert [h.security_id for h in next_day.bought] == ["Y"]
    assert not next_day.book.entries and not next_day.book.claims


def test_notice_clears_delayed_preference_without_freezing_a_vacant_slot():
    prior = start(preference=Preference(security_id="X", reason="miss", wait=2))
    day = Market(session="2026-11-27", securities={"X": row("X", 10), "Y": row("Y", 1)},
                 events=(TerminalNotice(security_id="X"),))
    result = advance(prior, day)
    assert result.book.preference is None
    assert [e.security_id for e in result.book.entries] == ["Y"]


def test_notice_has_no_settlement_value_and_cannot_replace_a_missing_mark():
    lot = Holding(slot=0, security_id="X", issuer_id="X", shares=2, peak=100, entry_signal=100)
    prior = start(cash=0, holdings=(lot,))
    notice = TerminalNotice(security_id="X")
    deal = CashDeal(security_id="X", cash_per_share=105)
    day = Market(session="2026-11-27", securities={"X": row("X", 10)}, signals={"X": 100},
                 events=(notice,))
    result = advance(prior, day)
    assert result.nav == 200 and result.book.holdings[0].shares == 2
    assert not result.book.cash and not result.book.claims and not result.book.cooling
    with pytest.raises(ValueError, match="valuation"):
        advance(prior, day.model_copy(update={"securities": {}}))
    with pytest.raises(ValueError, match="conflicting terminal"):
        advance(prior, day.model_copy(update={"events": (notice, deal)}))
    paid = advance(result.book, Market(session="2026-11-30", securities={}, events=(deal,)))
    assert paid.nav == paid.book.cash == 210 and not paid.book.holdings


def test_completed_days_replay_through_restart_and_full_exit():
    initial = start(initialized=False, formation_started=False)
    names = {str(i): row(str(i), -i, raw=1200) for i in range(25)}
    friday = Market(session="2026-11-27", securities=names)
    planned = advance(initial, friday).book
    assert len(planned.entries) == 20 and not planned.initialized
    assert planned.formation_started and not initial.history
    monday = Market(session="2026-11-30", securities=names,
                    quotes={k: Quote(raw_open=1200, signal_open=1200) for k in names},
                    signals={k: 1200 for k in names})
    opened = advance(planned, monday)
    assert opened == advance(Book.model_validate_json(planned.model_dump_json()), monday)
    assert opened.book.initialized and len(opened.bought) == 20
    assert all(0 < h.shares < 1 and h.age == 0 for h in opened.book.holdings)
    assert not opened.book.entries and opened.book.cash >= 0
    with pytest.raises(ValueError):
        advance(opened.book, monday)
    with pytest.raises(ValueError):
        advance(initial, monday)
    tuesday = Market(session="2026-12-01", securities={**names, "0": row("0", 0, raw=840)},
                     signals={**monday.signals, "0": 840})
    stopped = advance(opened.book, tuesday).book
    assert stopped.holdings[0].exit_reason == "stop" and not stopped.entries
    wednesday = Market(session="2026-12-02", securities=names, signals=monday.signals,
                       quotes={"0": Quote(raw_open=850, signal_open=850)},
                       events=(Dividend(security_id="0", source="d", per_share=2),))
    result = advance(stopped, wednesday)
    assert result == advance(Book.model_validate_json(stopped.model_dump_json()), wednesday)
    shares = stopped.holdings[0].shares
    assert result.sold == (stopped.holdings[0],) and len(result.book.holdings) == 19
    assert result.book.cash == stopped.cash + shares * 850 * D(".999")
    assert not result.book.entries and result.book.cooling[0].age == 0
    assert len(result.book.history) == 4 and result.book.claims[0].amount == shares * 2
    thursday = Market(session="2026-12-03", securities=names, signals=monday.signals)
    paid = advance(result.book, thursday)
    assert not paid.sold and not paid.book.claims and paid.book.cash == result.book.cash + shares * 2


def test_miss_binds_to_actual_pending_entry_and_never_replays_terminal_cancellation():
    prior = start(entries=(pending(),))
    day = Market(session="2026-11-27", securities={"X": row("X", 0), "Y": row("Y", 10)},
                 miss=Miss(security_id="X"))
    again = advance(prior, day)
    assert not again.bought and again.book.entries == (pending(),)
    with pytest.raises(ValueError, match="miss"):
        advance(start(), day)
    terminal = day.model_copy(update={"miss": None, "events": (CashDeal(security_id="X", cash_per_share=80),)})
    cancelled = advance(prior, terminal)
    assert not cancelled.bought and cancelled.book.preference is None
    assert cancelled.book.entries[0].security_id == "Y"


def test_delayed_merger_recognizes_wealth_once_and_rechecks_at_credit():
    held = Holding(slot=0, security_id="M", issuer_id="M", shares=2, peak=50, entry_signal=45,
                   exit_reason="stop")
    prior = start(cash=0, holdings=(held,))
    friday = Market(session="2026-11-27", securities={"X": row("X", 0)},
                    events=(CashDeal(security_id="M", cash_per_share=50, delay=1),))
    first = advance(prior, friday)
    assert first.nav == 100 and not first.sold and not first.book.cash
    assert not first.book.entries and first.book.preference.security_id == "X"
    monday = Market(session="2026-11-30", securities={"X": row("X", 0), "Y": row("Y", 10)})
    second = advance(Book.model_validate_json(first.book.model_dump_json()), monday)
    assert second.nav == second.book.cash == 100 and not second.book.claims
    entry, = second.book.entries
    assert entry.security_id == "X" and entry.intended == 5 and entry.slot == 1
    assert second.book.preference is None


def test_missing_signal_cannot_silently_disable_a_stop_or_pass_review():
    prior = start(holdings=(Holding(slot=0, security_id="X", issuer_id="X", shares=1,
                                   age=118, entry_signal=100, peak=100),))
    friday = Market(session="2026-11-27", securities={"X": RankedSecurity(ticker="X", issuer_id="X", raw_close=70)})
    with pytest.raises(ValueError, match="signal"):
        advance(prior, friday)
    deferred = advance(prior, friday.model_copy(update={"signals": {"X": None}})).book
    assert not deferred.holdings[0].reviewed and not deferred.holdings[0].exit_reason
    monday = Market(session="2026-11-30", securities=friday.securities, signals={"X": 70})
    assert advance(deferred, monday).book.holdings[0].exit_reason == "stop"


def test_merger_money_cannot_fund_this_open_but_a_sale_can():
    action = CashDeal(security_id="M", cash_per_share=500)
    day = Market(session="2026-11-27", securities={"X": row("X", 1)}, events=(action,),
                 quotes={"X": Quote(raw_open=100, signal_open=100)}, signals={"X": 100})
    merger = Holding(slot=1, security_id="M", issuer_id="M", shares=1, peak=500, entry_signal=450)
    prior = start(cash=0, entries=(pending(),), holdings=(merger,))
    result = advance(prior, day)
    assert not result.bought and result.cancelled == (pending(),)
    assert result.book.cash == 500 and result.book.entries[0].intended == 25
    selling = merger.model_copy(update={"exit_reason": "stop"})
    prior = start(cash=0, entries=(pending(),), holdings=(selling,))
    sale_day = day.model_copy(update={"events": (), "quotes": {**day.quotes, "M": Quote(raw_open=500, signal_open=500)}})
    sale = advance(prior, sale_day)
    assert sale.sold == (selling,) and len(sale.bought) == 1
    assert sale.book.cash == D("499.50") - sale.bought[0].shares * D("100.1")


def test_inconsistent_restart_and_ambiguous_openings_cannot_trade():
    with pytest.raises(ValueError, match="slot"):
        start(initialized=False, entries=(pending(), Entry(slot=0, security_id="Y", issuer_id="Y", intended=500)))
    with pytest.raises(ValueError, match="multiple"):
        start(entries=(pending(), pending().model_copy(update={"slot": 1})))
    with pytest.raises(ValueError, match="formation"):
        start(formation_started=False)
    with pytest.raises(ValueError, match="history"):
        prior = start(history=({"session": "2026-11-24", "order": ("X",)},))
        advance(prior, Market(session="2026-11-27", securities={}))
    quote = Quote(raw_open="10", signal_open="10")
    prior = start(entries=(pending(),))
    with pytest.raises(ValueError, match="unavailable"):
        advance(prior, Market(session="2026-11-27", securities={}, unavailable=("X",), quotes={"X": quote}))
    with pytest.raises(ValueError, match="opening"):
        advance(prior, Market(session="2026-11-27", securities={}))
    with pytest.raises(ValueError):
        Market(session="2026-11-27", securities={}, broker_status="UNKNOWN")


def test_effective_issuer_conflicts_cancel_before_open_and_never_choose_a_held_survivor():
    first = Holding(slot=1, security_id="A", issuer_id="A", shares=1, peak=100, entry_signal=95)
    second = first.model_copy(update={"slot": 2, "security_id": "B", "issuer_id": "B"})
    rows = {k: row(k, 1).model_copy(update={"issuer_id": "joined"}) for k in "ABX"}
    day = Market(session="2026-11-27", securities=rows, signals={k: 100 for k in rows},
                 quotes={"X": Quote(raw_open=100, signal_open=100)})
    prior = start(holdings=(first,), entries=(pending(),))
    result = advance(prior, day)
    assert not result.bought and result.cancelled == (pending(),)
    assert result.book.holdings[0].issuer_id == "joined" and not result.book.entries
    with pytest.raises(ValueError, match="issuer"):
        advance(start(holdings=(first, second)), day)


def test_first_cohort_rebinds_issuers_in_slot_order_and_requires_actual_first_fill():
    later = Entry(slot=1, security_id="Y", issuer_id="Y", intended=500)
    prior = start(initialized=False, entries=(later, pending()))
    names = {k: row(k, 1).model_copy(update={"issuer_id": "same"}) for k in "XY"}
    day = Market(session="2026-11-27", securities=names, signals={"X": 100},
                 quotes={"X": Quote(raw_open=100, signal_open=100)})
    result = advance(prior, day)
    assert [h.security_id for h in result.bought] == ["X"] and result.cancelled == (later,)
    assert result.book.initialized


def test_pending_exit_follows_delivery_and_cannot_sell_the_old_security():
    held = Holding(slot=0, security_id="M", issuer_id="M", shares=3, peak=50, age=19,
                   entry_signal=45, exit_reason="stop")
    prior = start(cash=0, holdings=(held,))
    deal = Conversion(security_id="M", delivered="X", issuer_id="X", source_scale=1,
                      ratio="0.5", cash_per_share=10, residual_price=80)
    friday = Market(session="2026-11-27", securities={"X": row("X", 1)},
                    quotes={"X": Quote(raw_open=80, signal_open=80)}, events=(deal,))
    result = advance(prior, friday)
    assert result.book.cash == D("149.92") and result.nav == result.book.cash
    assert not result.book.holdings and not result.book.entries
    assert result.sold[0].security_id == "X" and result.sold[0].shares == 1
    assert result.book.cooling[0].security_id == "X"


def test_review_uses_current_rank_once_even_when_there_is_no_admission_cash(monkeypatch):
    from stocker_batch import ranking

    calls = []
    original = ranking.durable_leadership

    def rank(names):
        calls.append(len(names))
        return original(names)

    monkeypatch.setattr(ranking, "durable_leadership", rank)
    held = Holding(slot=0, security_id="Z", issuer_id="Z", shares=1, peak=110, age=118,
                   entry_signal=105)
    prior = start(cash=0, holdings=(held,))
    names = {str(i): row(str(i), 1) for i in range(25)}
    day = Market(session="2026-11-27", securities={**names, "Z": row("Z", 500)}, signals={"Z": 100})
    result = advance(prior, day)
    assert calls == [26] and result.book.holdings[0].exit_reason == "review"
