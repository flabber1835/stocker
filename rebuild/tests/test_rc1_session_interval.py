from dataclasses import replace
from datetime import date
from uuid import UUID

import pytest

from stocker_batch import rc1_panel, rc1_prices
from stocker_batch.planning import PlanningRefused, closing_calendar
from test_rc1_panel import start


def weekend():
    catalog, prices, _ = start()
    monday = date(2026, 12, 14)
    days = tuple(closing_calendar(monday).sessions_window(monday, -301).date)
    friday = days[-2]
    key = UUID(int=1)
    item = replace(catalog.entries[key], since=days[0])
    today = replace(catalog, session=monday, entries={key: item})
    quote = prices.equities["A0"]
    bars = tuple(b.model_copy(update={"session": d}) for b, d in zip(quote.bars, days[:-1], strict=True))
    last = bars[-1].model_copy(update={"session": monday})

    def sample(sessions, rows, spy):
        return rc1_prices.Prices(sessions, {"A0": quote.model_copy(update={"bars": rows})}, dict.fromkeys(spy, 100.))

    previous = rc1_panel.assemble(replace(today, session=friday), sample(days[:-1], bars, days[:-1]), {},
                                  verified={key: (item.asset, days[0], friday)})
    return today, previous, sample((monday,), (last,), days[-2:]), sample(days[1:], (*bars[1:], last), days[1:])


@pytest.mark.parametrize("actions", [
    dict(rights_distributions=[dict(source_symbol="A0", new_symbol="RT", effective_date="2026-12-12")]),
    dict(forward_splits=[dict(symbol="A0", old_rate=1, new_rate=2, ex_date="2026-12-13")]),
])
def test_between_sessions_matches_historical_cut_and_cannot_support_a_leader(actions):
    catalog, prior, today, history = weekend()
    key = UUID(int=1)
    expected = rc1_panel.assemble(catalog, history, actions, verified={
        key: (catalog.entries[key].asset, history.sessions[0], catalog.session)}).series[key]
    assert not any(expected.bars[:-1]) and expected.bars[-1]
    assert rc1_panel.assemble(catalog, today, actions, previous=prior).series[key] == expected
    leaders = {str(key): prior.series[key].bars[-1].signal_close}
    with pytest.raises(PlanningRefused):
        rc1_panel.assemble(catalog, today, actions, previous=prior, leaders=leaders)
    with pytest.raises(PlanningRefused):
        rc1_panel.assemble(catalog, today, actions, previous=prior,
                           opening=dict(events=[], listings={str(key): dict(asset_id=str(key))}))
    assert all(rc1_panel.assemble(catalog, today, {}, previous=prior, leaders=leaders).series[key].bars)


def test_weekend_split_preserves_basis_checks_and_refuses_duplicate_terms():
    catalog, prior, today, _ = weekend()
    key = UUID(int=1)
    split = dict(symbol="A0", old_rate=1, new_rate=2, ex_date="2026-12-13")
    quote = today.equities["A0"]
    bar = quote.bars[0]
    changed = bar.model_copy(update={"signal_close": bar.signal_close * 2})
    today.equities["A0"] = quote.model_copy(update={"bars": (changed,)})
    panel = rc1_panel.assemble(catalog, today, dict(forward_splits=[split]), previous=prior)
    assert not any(panel.series[key].bars)
    with pytest.raises(PlanningRefused):
        rc1_panel.assemble(catalog, today, dict(forward_splits=[split, split]), previous=prior)
