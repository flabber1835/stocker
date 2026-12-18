"""Compare the same unowned candidate on daily and retrospective price bases."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch import rc1_collect, rc1_panel, rc1_prices, rc1_universe
from stocker_batch.planning import PlanningRefused
from test_figi_cache import NO
from test_rc1_panel import following, start


KEY = UUID(int=26)
SID = str(KEY)
SYMBOL = "A25"


def split_case(old=1, new=2, *, adjusted=False):
    catalog, prices, verified = start()
    prior = rc1_panel.assemble(catalog, prices, {}, verified=verified)
    current, today = following(prior)
    kind = "forward_splits" if new > old else "reverse_splits"
    row = dict(symbol=SYMBOL, ex_date=str(current.session), old_rate=old, new_rate=new,
               id=str(UUID(int=991)), process_date=str(current.session))
    if kind == "reverse_splits":
        row.update(new_symbol=SYMBOL, old_cusip="123456789", new_cusip="123456789")
    quote = today.equities[SYMBOL]
    raw = D(400) * old / new
    signal = D(400) if adjusted else raw
    bar = quote.bars[-1].model_copy(update=dict(raw_close=raw, signal_close=float(signal)))
    today.equities[SYMBOL] = quote.model_copy(update=dict(raw_open=raw, signal_open=signal, bars=(bar,)))
    return prior, current, today, {kind: [row]}


@pytest.mark.parametrize("old,new", [(1, 2), (10, 1)])
@pytest.mark.parametrize("adjusted", [False, True])
def test_daily_candidate_matches_historical_ranking_and_returns_on_both_closes(old, new, adjusted):
    prior, current, today, actions = split_case(old, new, adjusted=adjusted)
    _, leaders = rc1_universe.warmup(prior.catalog.session, prior.catalog, prior.series, prior.spy,
                                    D(125000), account=UUID(int=908), native=True)
    assert SID not in leaders.prices
    ratio = D(new) / old
    # A retrospective capture quotes earlier signals in post-split units.
    history = {ticker: q.bars for ticker, q in prior.prices.equities.items()}
    history[SYMBOL] = tuple(b.model_copy(update=dict(signal_close=b.signal_close / float(ratio)))
                            for b in history[SYMBOL])
    previous = prior
    for offset in (0, 1):
        if offset:
            day = current.session + timedelta(days=1)
            current = replace(current, session=day)
            rows = {}
            for ticker, quote in today.equities.items():
                last = quote.bars[-1]
                bar = last.model_copy(update=dict(session=day, raw_close=last.raw_close * D("1.02"),
                                                   signal_close=last.signal_close * 1.02))
                rows[ticker] = quote.model_copy(update=dict(bars=(bar,)))
            today = rc1_prices.Prices((day,), rows, {previous.catalog.session: 101., day: 100.})
        daily = rc1_panel.assemble(current, today, actions, previous=previous, leaders=leaders.prices)
        rows = {}
        for ticker, quote in today.equities.items():
            bar = quote.bars[-1]
            if ticker == SYMBOL:
                bar = bar.model_copy(update=dict(signal_close=float(bar.raw_close)))
            history[ticker] = (*history[ticker][1:], bar)
            rows[ticker] = quote.model_copy(update=dict(bars=history[ticker], signal_open=quote.raw_open))
        days = tuple(daily.spy)
        verified = {k: (s.asset, days[0], current.session) for k, s in prior.series.items()}
        historical = rc1_panel.assemble(current, rc1_prices.Prices(days, rows, daily.spy), actions, verified=verified)

        def ranked(panel):
            return rc1_universe.ranking(current.session, current, panel.series, held={})[0]

        local, reference = ranked(daily), ranked(historical)
        assert SID in reference and local.keys() == reference.keys()
        assert local[SID].signals.model_dump() == pytest.approx(reference[SID].signals.model_dump())
        assert local[SID].raw_close == reference[SID].raw_close
        bars = daily.series[KEY].bars
        assert len(bars) == 300 and all(bars)
        assert bars[-1].signal_close / bars[-2].signal_close == pytest.approx(
            history[SYMBOL][-1].signal_close / history[SYMBOL][-2].signal_close)
        assert daily.series[KEY].signal_scale == (1 if adjusted else ratio)
        if not offset:
            # Restore the exact saved scale, then verify the retained terms on the next daily pass.
            state = rc1_collect.Rolling(series=daily.series, spy=daily.spy, opens={}, bill="100")
            saved = rc1_collect.Rolling.model_validate_json(state.model_dump_json())
            previous = rc1_panel.History(current, saved.series, saved.spy)
    next(iter(actions.values()))[0]["new_rate"] = new * 2
    with pytest.raises(PlanningRefused, match="earlier price history"):
        rc1_panel.assemble(current, today, actions, previous=previous)


@pytest.mark.parametrize("fault", ["gap", "stale", "no_previous_trade", "no_trade", "open", "direction",
                                   "date", "alias", "same_symbol_alias", "cusip", "overlap", "cash", "identity",
                                   "reverse_cusip", "ineligible", "remapped", "required", "missing_id"])
def test_optional_split_does_not_bridge_disputed_evidence_or_cover_an_open_order(fault):
    prior, current, today, actions = split_case(adjusted=fault in {"no_previous_trade", "no_trade", "open", "date"})
    series, quote = prior.series[KEY], today.equities[SYMBOL]
    row = actions["forward_splits"][0]
    opening = None
    if fault in {"gap", "stale", "no_previous_trade"}:
        last = {"gap": None, "stale": series.bars[-2],
                "no_previous_trade": series.bars[-1].model_copy(update=dict(volume=0.))}[fault]
        prior.series[KEY] = replace(series, bars=(*series.bars[:-1], last))
    elif fault == "no_trade":
        today.equities[SYMBOL] = quote.model_copy(update=dict(bars=(quote.bars[0].model_copy(update=dict(volume=0.)),)))
    elif fault == "open":
        today.equities[SYMBOL] = quote.model_copy(update=dict(signal_open=D(199)))
    elif fault == "direction":
        row.update(new_rate=0.5)
    elif fault == "missing_id":
        del row["id"]
    elif fault == "date":
        row.update(effective_date=str(prior.catalog.session))
    elif fault == "alias":
        row.update(new_symbol="OTHER")
    elif fault == "same_symbol_alias":
        row.update(source_symbol=SYMBOL)
    elif fault == "cusip":
        row.update(cusip="123456789", new_cusip="111111111")
    elif fault == "reverse_cusip":
        prior, current, today, actions = split_case(10, 1)
        reverse = actions["reverse_splits"][0]
        del reverse["new_symbol"]
        reverse.update(new_cusip="111111111")
    elif fault == "overlap":
        actions["rights_distributions"] = [dict(source_symbol=SYMBOL, new_symbol="RT", ex_date=row["ex_date"])]
    elif fault == "cash":
        actions["cash_dividends"] = [dict(symbol=SYMBOL, ex_date=row["ex_date"])]
    elif fault in {"identity", "ineligible"}:
        entry = prior.catalog.entries[KEY]
        changed = (replace(entry, asset=series.asset.model_copy(update={"exchange": "NASDAQ"}))
                   if fault == "identity" else replace(entry, decision=NO))
        prior = replace(prior, catalog=replace(prior.catalog, entries=prior.catalog.entries | {KEY: changed}))
    elif fault == "remapped":
        prior.series[KEY] = replace(series, permanent_id=UUID(int=352))
    else:
        opening = dict(events=[], listings={SID: dict(asset_id=SID)})
    daily = rc1_panel.assemble(current, today, actions, previous=prior, opening=opening)
    assert not any(daily.series[KEY].bars)
    assert all(daily.series[UUID(int=1)].bars)


def test_duplicate_splits_still_refuse_the_panel():
    prior, current, today, actions = split_case()
    actions["forward_splits"] *= 2
    with pytest.raises(PlanningRefused):
        rc1_panel.assemble(current, today, actions, previous=prior)
