from dataclasses import replace
from datetime import date, timedelta

import pytest

from stocker_batch import rc1_history as history
from stocker_batch.planning import PlanningRefused
from stocker_batch.rc1_universe import Series, Observation
from test_figi import BRK

START = date(2026, 12, 7)
DAYS = tuple(START + timedelta(days=i) for i in range(5))
END = DAYS[-1]


def sample(*prices):
    bars = tuple(Observation(session=str(day), signal_close=float(px), raw_close="20", volume=10.)
                 if px else None for day, px in zip(DAYS, prices, strict=True))
    return Series(BRK, START, END, bars)


def test_merger_blocks_both_literal_histories_even_if_their_prices_are_smooth():
    action = dict(acquiree_symbol="OLD", acquirer_symbol=BRK.ticker, effective_date="2026-12-10")
    index = history.action_index({"stock_mergers": [action, action]})
    before = sample(10, 10, 10, 10, 10)
    for name in ("OLD", BRK.ticker):
        series = replace(before, asset=BRK.model_copy(update={"ticker": name}))
        result = history.screen(series, index, END)
        assert result.bars == (None,) * 4 + (before.bars[-1],)
        assert result.valid_from == END
    with pytest.raises(PlanningRefused):
        history.action_index({"stock_mergers": [dict(action, acquirer_symbol=None)]})


def test_only_consistent_splits_preserve_the_price_history():
    bars = sample(10, 10, 20, 20, 20)
    split = dict(symbol=BRK.ticker, old_rate="1", new_rate="2", ex_date=str(DAYS[2]))
    def screen(terms, series=bars):
        return history.screen(series, history.action_index({"forward_splits": terms}), END)
    assert screen([split]) == bars
    assert screen([]).valid_from == DAYS[3]
    for change in [dict(old_rate=None), dict(new_rate="3"), dict(new_symbol="NEW")]:
        assert screen([split | change]).valid_from == DAYS[3]
    assert screen([split], sample(10, None, 20, 20, 20)).valid_from == DAYS[3]
    assert screen([split], sample(10, 10, None, 20, 20)).valid_from == DAYS[3]
    with pytest.raises(PlanningRefused):
        screen([split, dict(split, new_rate=3)])


def test_reset_preserves_gaps_and_does_not_look_ahead_or_expand_coverage():
    before = sample(20, 20, 20, None, 20)
    row = dict(old_symbol="OLD", new_symbol=BRK.ticker, process_date="2026-12-08")
    later = dict(row, process_date="2026-12-15")
    index = history.action_index({"name_changes": [row, later], "cash_dividends": [
        dict(symbol=BRK.ticker, ex_date="2026-12-11")]})
    result = history.screen(before, index, END)
    assert result.valid_from == DAYS[2] and result.bars == (None, None, *before.bars[2:])
    assert history.screen(replace(before, valid_from=END), index, END).valid_from == END
    with pytest.raises(PlanningRefused):
        history.action_index({"name_changes": [dict(row, process_date=None)]})
    with pytest.raises(PlanningRefused):
        history.screen(before, index, DAYS[2])


def test_native_panel_cannot_fill_from_another_exchange_or_before_observed_identity():
    from stocker_batch.figi_cache import Catalog, Entry
    from test_figi_cache import YES

    roster = Catalog(END, {BRK.asset_id: Entry(BRK, START, YES, DAYS[1])})
    prices = sample(20, 20, 20, 20, 20).bars
    groups = {"name_changes": [dict(old_symbol="OLD", new_symbol=BRK.ticker,
                                     process_date=str(DAYS[2]))]}
    panel = history.observed_panel(roster, {BRK: prices}, groups)
    assert panel[BRK.asset_id].valid_from == DAYS[3]
    assert history.observed_panel(roster, {BRK: prices}, {})[BRK.asset_id].valid_from == DAYS[1]
    with pytest.raises(PlanningRefused):
        history.observed_panel(roster, {BRK.model_copy(update={"exchange": "NASDAQ"}): prices}, groups)
