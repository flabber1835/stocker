"""Round trip a complete synthetic acquisition through the real 426-session reader."""

from datetime import datetime, time, timedelta
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import alpaca_data, figi, rc1_actions, rc1_cold_start as cold
from stocker_batch.planning import PlanningRefused, closing_calendar
from test_figi_cache import YES
from test_qualify_cash_buyer import receipt
from test_rc1_cold_start import offline
from test_rc1_formation import CASH, DAYS, D
from test_rc1_online import ROWS, call
from tools import qualify_cash_buyer as buyer


DAY = DAYS[-1]
ASSET, = figi.inventory([ROWS[24]])
DEAL = dict(id=str(UUID(int=941)), effective_date=str(DAY), process_date=str(DAY),
            acquirer_symbol=ASSET.ticker, acquirer_cusip="594918104", rate=D("12.50"),
            acquiree_symbol="TARGET", acquiree_cusip="037833100")


def _page(origin, path, params):
    page = dict(next_page_token=None)
    if path == rc1_actions.PATH:
        rows = [DEAL] if params["start"] <= str(DAY) <= params["end"] else []
        return page | dict(corporate_actions=dict(cash_mergers=rows))
    if path == "/v2/options/contracts":
        return page | dict(option_contracts=[call(row, params["expiration_date"]) for row in ROWS])
    assert origin == alpaca_data.DATA_ORIGIN
    names = params["symbols"].split(",")
    if len(names) > 13:
        if "page_token" in params:
            names = names[13:]
        else:
            names = names[:13]
            page["next_page_token"] = "remaining"
    rows = {name: [] for name in names}
    auctions = path == "/v2/stocks/auctions"
    assert auctions or path == "/v2/stocks/bars"
    for i, day in enumerate(DAYS):
        if str(day) < params["start"][:10]:
            continue
        stamp = datetime.combine(day, time.min, alpaca_data.MARKET_ZONE).isoformat()
        for name in names:
            price = D(550 if name == ASSET.ticker and day == DAY else 100 + i)
            if auctions:
                closing = dict(c="M", p=price, x="N", t=f"{day}T20:00:00Z")
                rows[name].append(dict(d=str(day), c=[closing]))
            else:
                close = D(300 + i + i % 7) if name == "SPY" else price
                rows[name].append(dict(t=stamp, c=close, o=close, v=D(1_000_000)))
    return page | {"auctions" if auctions else "bars": rows}


def test_sealed_auction_and_price_pages_rebuild_without_any_online_reader(tmp_path, monkeypatch):
    offline(monkeypatch)
    monkeypatch.setattr("socket.socket.connect", lambda *_: pytest.fail("network access"))
    close = closing_calendar(DAY).session_close(DAY).to_pydatetime()
    monkeypatch.setattr(cold.inputs, "now", lambda: close + timedelta(hours=1))
    client, source, mapper = Mock(), Mock(), Mock()
    client.request.return_value = ROWS
    source._get_json.side_effect = _page
    mapper.lookup.side_effect = lambda batch: (YES,) * len(batch)
    root, extra = tmp_path / "study", tmp_path / "lookup"
    with monkeypatch.context() as historical:
        # Recreate a sealed study collected before the buyer lookup existed.
        historical.setattr(cold.formation.rc1_cash_continuity, "capture", lambda *_: {})
        assert cold.acquire(root, DAY, CASH, client, source, mapper)["verified"] == 26
    seal = cold._receipt(root)
    proofs = receipt(extra, seal, DEAL, ASSET)
    with pytest.raises(PlanningRefused) as old:
        cold.qualify(root, DAY, CASH)
    assert old.value.reason == "RC1_CONTINUING_LEADER_UNPROVEN"
    result = buyer.replay(root, DAY, CASH, seal, extra, proofs)["result"]
    assert len(result["trail"]) == 127 and not (root / cold.REPORT).exists()
    assert result["trail"][-1]["continued"] == [
        dict(action=rc1_actions.fingerprint("cash_mergers", DEAL), security=str(ASSET.asset_id), signal=550.)]
    # The cohort starts at 359. Its last close averages one 550 and twenty-four 525s.
    assert result["measurements"]["levels"][-1] == pytest.approx(526 / 359, rel=1e-13)
    assert cold._receipt(root) == seal
