from dataclasses import replace
from decimal import Decimal
import json
import sys
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import __main__, alpaca_paper, figi, figi_cache, rc1_universe as universe
from stocker_batch.planning import PlanningRefused
from test_figi import ROW, asset
from test_figi_cache import DAY, NEXT, NO, UNKNOWN, YES
from test_v3_warmup import END, panel


def test_command_binds_paper_once_and_reuses_inventory_even_offline(disposable_database, monkeypatch, capsys):
    monkeypatch.setenv("STOCKER_PLANNING_DSN", disposable_database)
    monkeypatch.delenv("STOCKER_PAPER_DSN", raising=False)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "init-db"])
    assert __main__.main() == 0
    capsys.readouterr()
    clock = Mock()
    monkeypatch.setattr(universe, "datetime", clock)
    clock.now.return_value.date.return_value = DAY
    broker = Mock()
    broker.request.return_value = [asset("ABC"), asset("SPY", 2), asset("XYZ", 3)]
    bind = Mock(return_value=broker)
    monkeypatch.setattr(alpaca_paper, "client_from_environment", bind)
    lookup = Mock(side_effect=[(YES, NO, UNKNOWN), (YES,)])
    monkeypatch.setattr(figi.Mapper, "lookup", lookup)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "refresh-rc1-universe", str(DAY)])
    assert __main__.main() == 0
    first = json.loads(capsys.readouterr().out)
    assert first == dict(status="classified", listings=3, session=str(DAY), eligible=1,
                         excluded=1, unresolved=1, carried=0)
    bind.side_effect = AssertionError("no credentials on replay")
    assert __main__.main() == 0
    assert json.loads(capsys.readouterr().out) == first
    broker.account.assert_called_once_with()
    broker.request.assert_called_once_with("/v2/assets?status=active&asset_class=us_equity")
    bind.side_effect = None
    clock.now.return_value.date.return_value = NEXT
    assert universe.refresh_summary(disposable_database, NEXT) == dict(
        first, session=str(NEXT), eligible=2, unresolved=0, carried=2)
    assert [[r.ticker for r in call.args[0]] for call in lookup.call_args_list] == [["ABC", "SPY", "XYZ"], ["XYZ"]]


def test_account_mismatch_blocks_inventory_and_provider_failure_is_not_success(monkeypatch):
    broker = Mock()
    broker.account.side_effect = alpaca_paper.PaperReadBlocked("PAPER_ACCOUNT_MISMATCH")
    monkeypatch.setattr(alpaca_paper, "client_from_environment", lambda: broker)
    with pytest.raises(alpaca_paper.PaperReadBlocked):
        universe._assets()
    broker.request.assert_not_called()
    monkeypatch.setattr(universe, "observe", Mock(side_effect=figi.unavailable()))
    assert universe.refresh_summary("dsn", DAY) == dict(status="blocked", reason="RC1_FIGI_UNAVAILABLE")


def population():
    spy, old = panel()
    listings = figi.inventory([asset(f"A{i}", i + 1) for i in range(28)])
    prices = {}
    entries = {}
    for listing in listings:
        key = listing.asset_id
        row = old["0"]
        prices[key] = universe.Series(listing, row.first, END, row.bars)
        result = dict(ROW, ticker=listing.ticker, securityType="ADR", securityType2="Depositary Receipt")
        decision = {27: NO, 28: UNKNOWN}.get(key.int, figi.decide(listing, {"data": [result]}))
        entries[key] = figi_cache.Entry(listing, END, decision)
    return spy, figi_cache.Catalog(END, entries), prices


def test_classification_drives_the_same_warmup_and_daily_rankings():
    spy, catalog, prices = population()
    key = UUID(int=1)
    prices[key] = replace(prices[key], valid_from=END)
    seed, leaders = universe.warmup(END, catalog, prices, spy, Decimal(125000))
    ranked, _ = universe.ranking(END, catalog, prices, held={str(UUID(int=2)): "A1"})
    assert seed.market.securities == ranked
    assert set(ranked) == {str(UUID(int=i)) for i in range(2, 27)}
    assert all(row.issuer_id == "SID:" + sid for sid, row in ranked.items())
    assert len(leaders.levels) == 41


@pytest.mark.parametrize("fault", ["date", "batch", "missing", "ticker", "exchange", "uuid", "interval", "held", "rename"])
def test_unverified_listings_cannot_change_the_rankings(fault):
    _, catalog, prices = population()
    key = UUID(int=1)
    row = prices[key]
    held = {}
    if fault == "date":
        catalog = replace(catalog, session=DAY)
    elif fault == "batch":
        catalog.entries[key] = replace(catalog.entries[key], decision=None)
    elif fault == "missing":
        prices.pop(key)
    elif fault == "interval":
        prices[key] = replace(row, valid_through=row.valid_from)
    elif fault == "held":
        held = {str(UUID(int=28)): "A27"}
    elif fault == "rename":
        held = {str(key): "OLD"}
    else:
        change = {"ticker": "DIFFERENT", "exchange": "NASDAQ", "asset_id": UUID(int=27)}
        field = "asset_id" if fault == "uuid" else fault
        prices[key] = replace(row, asset=row.asset.model_copy(update={field: change[field]}))
    with pytest.raises(PlanningRefused):
        universe.ranking(END, catalog, prices, held=held)
