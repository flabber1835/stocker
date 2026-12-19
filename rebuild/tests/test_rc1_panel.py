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


def split_evidence(current, event, family, new, old):
    sid = event["security_id"]
    listing = dict(asset_id=sid, session=str(current.session), ticker="A0", issuer_id="issuer", cusip="123456789")
    identifier = str(UUID(int=901))
    row = dict(id=identifier, symbol="A0", ex_date=str(current.session), new_rate=Decimal(new), old_rate=Decimal(old))
    if family == "forward_splits":
        row["cusip"] = listing["cusip"]
    else:
        row.update(old_cusip=listing["cusip"], new_cusip=listing["cusip"])
    return (dict(events=[event], listings={sid: listing}, terms=[dict(event=event, action=identifier)]),
            {family: [row]})


def test_same_asset_split_after_sealed_formation_needs_contiguous_evidence():
    catalog, prices, verified = start()
    prior = rc1_panel.assemble(catalog, prices, {}, verified=verified)
    current, today = following(prior)
    prior = replace(prior, catalog=None)
    key = UUID(int=1)
    sid = str(key)
    current.entries[key] = replace(current.entries[key], since=current.session, observed=current.session)
    quote = today.equities["A0"]
    today.equities["A0"] = quote.model_copy(update=dict(signal_open=quote.raw_open))
    event = dict(kind="split", security_id=sid, ratio="2")
    evidence, actions = split_evidence(current, event, "forward_splits", 2, 1)

    def build():
        return rc1_panel.assemble(current, today, actions, previous=prior, opening=evidence)

    assert build().series[key].signal_scale == 2
    current.entries[key] = replace(current.entries[key], since=END)
    with pytest.raises(PlanningRefused):
        build()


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


def test_late_listing_can_seed_without_earlier_bars_but_unknown_origin_cannot():
    catalog, prices, verified = start()
    key = UUID(int=1)
    verified[key] = catalog.entries[key].asset, END, END
    panel = rc1_panel.assemble(catalog, prices, {}, verified=verified)
    account = UUID(int=81)
    seed = panel.origin(Decimal(125000), account)
    assert str(key) not in seed.market.securities
    assert panel.origin_history[key].first == END and not panel.origin_history[key].bars
    with pytest.raises(PlanningRefused) as blocked:
        replace(panel, origin_history={}).origin(Decimal(125000), account)
    assert blocked.value.reason == "RC1_ORIGIN_HISTORY_REQUIRED"
    current, today = following(panel)
    assert not rc1_panel.assemble(current, today, {}, previous=panel).origin_history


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


def test_late_stock_dividend_blocks_reuse_only_when_prices_cross_the_ex_date():
    catalog, prices, verified = start()
    prior = rc1_panel.assemble(catalog, prices, {}, verified=verified)
    current, today = following(prior)
    event = dict(symbol="A0", ex_date="2026-12-01", process_date="2026-12-22", rate="1.05")
    actions = {"stock_dividends": [event]}
    with pytest.raises(PlanningRefused) as late:
        rc1_panel.assemble(current, today, actions, previous=prior)
    assert late.value.reason == "RC1_PRIOR_ACTION_CONFLICT"
    screened = rc1_panel.assemble(catalog, prices, actions, verified=verified)
    updated = rc1_panel.assemble(current, today, actions, previous=screened)
    row = updated.series[UUID(int=1)]
    assert str(row.valid_from) == "2026-12-02"
    assert row.bars[-1] and all(not b or b.session >= row.valid_from for b in row.bars)
    assert rc1_panel.assemble(current, today, {"cash_dividends": [event]}, previous=prior).series != updated.series


def test_historical_split_checks_the_specific_retained_pair():
    catalog, prices, verified = start()
    item = prices.equities["A0"]
    bars = (*item.bars[:-1], item.bars[-1].model_copy(update={"raw_close": item.bars[-1].raw_close / 2}))
    prices.equities["A0"] = item.model_copy(update={"bars": bars})
    split = dict(symbol="A0", ex_date=str(END), new_rate=2, old_rate=1)
    actions = {"forward_splits": [split]}
    prior = rc1_panel.assemble(catalog, prices, actions, verified=verified)
    current, today = following(prior)
    assert all(rc1_panel.assemble(current, today, actions, previous=prior).series[UUID(int=1)].bars)
    with pytest.raises(PlanningRefused) as changed:
        rc1_panel.assemble(current, today, {"forward_splits": [dict(split, new_rate=3)]}, previous=prior)
    assert changed.value.reason == "RC1_PRIOR_ACTION_CONFLICT"
    key = UUID(int=1)
    before = prior.series[key]
    gap = replace(before, bars=(*before.bars[:-2], None, before.bars[-1]))
    missing = replace(prior, series={**prior.series, key: gap})
    with pytest.raises(PlanningRefused) as incomplete:
        rc1_panel.assemble(current, today, actions, previous=missing)
    assert incomplete.value.reason == "RC1_PRIOR_ACTION_CONFLICT"


def test_confirmed_already_adjusted_split_never_rescales_signals_or_bridges_a_gap():
    catalog, prices, verified = start()
    prior = rc1_panel.assemble(catalog, prices, {}, verified=verified)
    current, today = following(prior)
    key = UUID(int=1)
    sid = str(key)
    quote = today.equities["A0"]
    bar = quote.bars[-1]
    adjusted = bar.model_copy(update={"raw_close": bar.raw_close * 10})
    today.equities["A0"] = quote.model_copy(update=dict(raw_open=Decimal(1000), signal_open=Decimal(100),
                                                       bars=(adjusted,)))
    event = dict(kind="split", security_id=sid, ratio="0.1")
    evidence, actions = split_evidence(current, event, "reverse_splits", 1, 10)

    def build():
        return rc1_panel.assemble(current, today, actions, previous=prior, opening=evidence)

    panel = build()
    market, _ = panel.closing_inputs({sid: "A0"})
    assert market.quotes[sid].signal_open == 100 and market.signals[sid] == bar.signal_close
    current.entries[key] = replace(current.entries[key], since=current.session)
    with pytest.raises(PlanningRefused):
        build()
    current.entries[key] = catalog.entries[key]
    today.equities["A0"] = today.equities["A0"].model_copy(update={"signal_open": Decimal(1000)})
    with pytest.raises(PlanningRefused):
        build()
