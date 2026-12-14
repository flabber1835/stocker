from dataclasses import replace
from decimal import Decimal
from uuid import UUID

import pytest

from stocker_batch import rc1_panel, rc1_prices, rc1_signals
from stocker_batch.planning import PlanningRefused
from test_rc1_universe import population
from test_v3_warmup import END


def start():
    spy, catalog, series = population()
    catalog = replace(catalog, entries={k: replace(v, since=END) for k, v in catalog.entries.items()})
    aligned = tuple(b.model_copy(update={"raw_close": Decimal(str(b.signal_close))})
                    for b in series[UUID(int=1)].bars)
    quotes = {}
    verified = {}
    for key, item in catalog.entries.items():
        if item.decision.status == "eligible":
            row = series[key]
            verified[key] = item.asset, row.valid_from, END
            quotes[item.asset.ticker] = rc1_prices.Quotes(bars=aligned, raw_open="70", signal_open="100")
    return catalog, rc1_prices.Prices(tuple(spy), quotes, spy), verified


def following(previous):
    session = END.replace(day=9)
    rows = {}
    for symbol, item in previous.prices.equities.items():
        bar = item.bars[-1].model_copy(update={"session": session})
        rows[symbol] = item.model_copy(update={"bars": (bar,)})
    return replace(previous.catalog, session=session), rc1_prices.Prices((session,), rows, {END: 100., session: 101.})


def test_first_observation_is_not_a_historical_listing_and_held_identity_cannot_change():
    catalog, prices, verified = start()
    key = UUID(int=1)
    assert not any(rc1_panel.assemble(catalog, prices, {}).series[key].bars[:-1])
    wrong = dict(verified)
    wrong[key] = verified[UUID(int=2)]
    with pytest.raises(PlanningRefused):
        rc1_panel.assemble(catalog, prices, {}, verified=wrong)
    prior = rc1_panel.assemble(catalog, prices, {}, verified=verified)
    seed = prior.origin(Decimal("125000"), UUID(int=8))
    assert isinstance(seed.signals, rc1_signals.Start)
    current, today = following(prior)
    panel = rc1_panel.assemble(current, today, {}, previous=prior)
    market, signals = panel.closing_inputs({str(key): "A0"})
    assert market.quotes[str(key)].raw_open == 70
    assert signals.spy[-1] == pytest.approx(prior.spy[END] * 1.01)
    assert len(panel.series[key].bars) == len(panel.spy) == 300
    assert signals.owned[str(key)].closes[-1] == market.signals[str(key)]
    with pytest.raises(PlanningRefused):
        panel.closing_inputs({str(key): "OLD"})
    with pytest.raises(PlanningRefused):
        rc1_panel.assemble(current, today, {}, previous=panel)


def test_history_break_and_missing_marks_never_fill_a_held_gap():
    catalog, prices, verified = start()
    prior = rc1_panel.assemble(catalog, prices, {}, verified=verified)
    current, today = following(prior)
    key = UUID(int=1)
    current = replace(current, entries=current.entries.copy())
    current.entries[key] = replace(current.entries[key], since=current.session)
    panel = rc1_panel.assemble(current, today, {}, previous=prior)
    assert not any(panel.series[key].bars[:-1])
    with pytest.raises(PlanningRefused):
        panel.closing_inputs({str(key): "A0"})
    current = replace(current, entries=prior.catalog.entries)
    quote = today.equities["A0"]
    today.equities["A0"] = quote.model_copy(update={"bars": (None,)})
    with pytest.raises(PlanningRefused):
        rc1_panel.assemble(current, today, {}, previous=prior).closing_inputs({str(key): "A0"})


def test_action_during_missing_bar_cuts_history_and_next_day_cannot_reuse_it():
    catalog, prices, verified = start()
    prior = rc1_panel.assemble(catalog, prices, {}, verified=verified)
    current, today = following(prior)
    key = UUID(int=1)
    today.equities["A0"] = today.equities["A0"].model_copy(update={"bars": (None,)})
    actions = {"rights_distributions": [
        dict(source_symbol="A0", new_symbol="RT", ex_date=str(current.session))]}
    panel = rc1_panel.assemble(current, today, actions, previous=prior)
    assert not any(panel.series[key].bars)
