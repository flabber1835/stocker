"""A controller constituent may split without a corresponding book event."""

from decimal import Decimal
from uuid import UUID

import pytest

from stocker_batch import rc1_collect
from test_rc1_rehearsal_actions import rehearsal
from test_v3_feed import ID


@pytest.mark.parametrize("mode", ["unadjusted", "adjusted", "gap", "duplicate"])
def test_unowned_split_or_missing_close_never_corrupts_rolling_prices(rehearsal, mode):
    r = rehearsal
    prior = r.plan["measurement_state"]
    held = r.plan["action_tickers"]
    sid = min(prior["prices"].keys() - held.keys())
    symbol = r.catalog.entries[UUID(sid)].asset.ticker
    r.next()
    row = dict(symbol=symbol, id=ID, cusip=symbol.zfill(9), ex_date=str(r.day),
               process_date=str(r.day), effective_date=None, new_rate=2, old_rate=1)
    quote = r.prices.equities[symbol]
    signal = 400 if mode == "adjusted" else 200
    bar = quote.bars[-1].model_copy(update=dict(raw_close=Decimal(200), signal_close=float(signal)))
    r.prices.equities[symbol] = quote.model_copy(update=dict(
        raw_open=Decimal(200), signal_open=Decimal(signal), bars=(None if mode == "gap" else bar,)))
    if mode != "gap":
        r.actions = {"forward_splits": [row]}
    if mode == "duplicate":
        r.actions["forward_splits"].append(dict(row, id=str(UUID(int=9986))))
    if mode in ("gap", "duplicate"):
        before = rc1_collect.latest(r.db)
        assert r.run()["status"] == "blocked"
        assert rc1_collect.latest(r.db) == before
        return
    assert r.close() == "1"
    assert r.plan["measurement_state"]["levels"][-1] == prior["levels"][-1]
    assert r.plan["measurement_state"]["prices"][sid] == 400
    assert sid not in r.plan["action_tickers"]
    assert r.db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
