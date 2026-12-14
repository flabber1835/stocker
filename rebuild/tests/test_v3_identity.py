from uuid import UUID

import pytest

from stocker_batch.planning import PlanningRefused
from stocker_batch.v3_feed import Rename, observe
from test_v3_feed import DAY, ID, feed, listing
from test_v3_posting import cycle


def change(day, previous, target):
    return dict(id=ID, old_symbol=previous, new_symbol=target.ticker, process_date=str(day),
                old_cusip=target.cusip, new_cusip=target.cusip)


def test_ticker_history_uses_effective_session_and_same_security():
    target = listing(ticker="GAP")
    rename = Rename(security_id="stable", effective=str(DAY), previous="GPS", provider_id=ID,
                    reference="effective session confirmed")
    row = change(DAY, "GPS", target)
    def check(rows, scope=None):
        return observe(feed(name_changes=rows), DAY, scope or {"stable": target}, renames=(rename,))
    assert check([row]) == ()
    for bad in ([], [row, row], [dict(row, old_symbol="OTHER")], [dict(row, new_cusip="999999999")],
                [dict(row, id=str(UUID(int=91)))], [dict(row, effective_date="2026-11-25")]):
        with pytest.raises(PlanningRefused):
            check(bad)
    with pytest.raises(PlanningRefused):
        check([row], {"stable": target, "reuse": listing(ticker="GPS", cusip="987654321", asset_id=UUID(int=8))})
    with pytest.raises(PlanningRefused):
        observe(feed(name_changes=[row]), DAY, {"stable": target})


def test_confirmed_rename_carries_same_shares_across_restart_and_close(cycle):
    c = cycle
    directory = c.directory()
    sid = next(iter(directory))
    target = directory[sid].model_copy(update={"ticker": "GAP"})
    directory[sid] = target
    rename = Rename(security_id=sid, previous=sid, provider_id=ID, effective=str(c.day), reference="review")
    row = change(c.day, sid, target)
    market = feed(name_changes=[row])
    with pytest.raises(PlanningRefused):
        c.stage(market, directory=directory)
    with pytest.raises(PlanningRefused):
        c.stage(market, directory=directory | {sid: target.model_copy(update={"asset_id": UUID(int=51)})},
                renames=(rename,))
    market._get_json.assert_not_called()
    for _ in range(2):
        assert c.stage(market, directory=directory, renames=(rename,)) == ()
    assert market._get_json.call_count == 1
    assert {sid, "GAP"} <= set(market._get_json.call_args.args[2]["symbols"].split(","))
    with pytest.raises(PlanningRefused):
        c.stage(market, directory=directory)
    assert c.open()["status"] == "no_trade"
    with pytest.raises(PlanningRefused):
        c.advance()
    c.securities[sid]["ticker"] = "GAP"
    c.advance()
    assert c.stage(feed(name_changes=[row]), directory=c.directory() | {
        sid: target.model_copy(update={"session": c.day})
    }) == ()
    assert c.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id=%s", (sid,)).fetchone() == (25,)
    assert c.db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
