"""Compare a paired cold start with the untouched RC1 formation implementation."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
import json
from uuid import UUID

import pytest

from research.paired_cold_start import rebuilt
from stocker_batch import figi, rc1_formation as formation
from stocker_batch.planning import PlanningRefused, closing_calendar


DAYS = tuple(closing_calendar(date(2026, 12, 17)).sessions_window("2026-12-17", -469).date)
DIGEST = "a" * 64


def _panel(*, drop=None):
    prices = [Decimal(100 + i) * (Decimal("0.5") if drop and i >= drop else 1) for i in range(469)]
    bars = tuple(formation.Observation(session=str(day), raw_close=str(p), signal_close=float(p), volume=1e6)
                 for day, p in zip(DAYS, prices, strict=True))
    openings = {day: (p, p) for day, p in zip(DAYS, prices, strict=True)}
    stocks = {}
    for number in range(1, 31):
        asset = figi.Identity(asset_id=UUID(int=number), ticker=f"A{number:02d}", exchange="NYSE")
        stocks[str(asset.asset_id)] = formation.Stock(asset, DAYS[0], bars, openings.copy())
    return formation.Panel(DAYS, {day: 300. + i + i % 7 for i, day in enumerate(DAYS)}, stocks, {}, {})


def test_complete_history_matches_rc1_and_carries_controller_across_october():
    panel = _panel(drop=427)
    days = DAYS[:426]
    cut = replace(panel, days=days, spy={day: panel.spy[day] for day in days},
                  stocks={key: replace(stock, bars=stock.bars[:426],
                                       opens={day: stock.opens[day] for day in days})
                          for key, stock in panel.stocks.items()})
    expected = formation.replay(cut, Decimal("50000"))
    rows = list(rebuilt.run(panel, None, DIGEST))
    assert len(rows) == 170 and [row["session"] for row in rows] == list(map(str, DAYS[299:]))
    assert rows[0]["session"] == "2026-04-17" and rows[126]["session"] == "2026-10-16"
    assert rows[-1]["details"]["opening"] == "2026-12-18"
    assert rows[-1]["details"]["controller"]["closes"] == 170
    assert json.dumps(rows, allow_nan=False)
    for actual, reference in zip(rows[:127], expected["trail"], strict=True):
        for key in ("session", "exposure", "cash", "nav"):
            assert actual[key] == reference[key]
        for key in ("book", "opening", "peak", "observation", "actions", "continued"):
            assert actual["details"][key] == reference[key]
        assert len(actual["holdings"]) == reference["holdings"]
        assert len(actual["entries"]) == reference["entries"]
        assert actual["details"]["inputs"] == DIGEST
    assert rows[126]["details"]["controller"] == expected["controller"]
    assert not rows[0]["holdings"] and len(rows[0]["entries"]) == 20
    assert rows[0]["entries"] == sorted(rows[1]["holdings"])
    assert rows[0]["entries"] == sorted(rows[0]["details"]["rank"][:20])
    assert all(Decimal(qty) % 1 for qty in rows[1]["holdings"].values())
    assert not rows[127]["exits"]
    assert rows[128]["exits"] == sorted(rows[128]["holdings"]) == rows[129]["details"]["sold"]
    assert len(rows[128]["exits"]) == 20


@pytest.mark.parametrize("fault", ["date", "benchmark", "ticker", "id", "bars"])
def test_incomplete_or_ambiguous_inputs_fail_before_emitting_a_decision(fault):
    panel = _panel()
    first, second = list(panel.stocks)[:2]
    stock = panel.stocks[first]
    if fault == "date":
        panel = replace(panel, days=DAYS[:-1])
    elif fault == "benchmark":
        del panel.spy[DAYS[-1]]
    elif fault == "ticker":
        duplicate = stock.asset.model_copy(update={"ticker": panel.stocks[second].asset.ticker})
        panel.stocks[first] = replace(stock, asset=duplicate)
    elif fault == "id":
        panel.stocks[str(UUID(int=190))] = panel.stocks.pop(first)
    else:
        panel.stocks[first] = replace(stock, bars=(*stock.bars[:-1], stock.bars[-2]))
    with pytest.raises(ValueError):
        next(rebuilt.run(panel, None, DIGEST))


def test_missing_owned_open_stops_before_an_invented_fill():
    panel = _panel()
    for stock in panel.stocks.values():
        del stock.opens[DAYS[300]]
    rows = rebuilt.run(panel, None, DIGEST)
    assert next(rows)["session"] == "2026-04-17"
    with pytest.raises(PlanningRefused) as error:
        next(rows)
    assert error.value.reason == "RC1_FORMATION_MARK_REQUIRED"
