from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import psycopg
import pytest

from stocker_batch import v3_cycle, v3_warmup as warm
from stocker_batch.postgres import canonical_json
from test_v3_history import initialize

END = date(2026, 12, 8)


def panel():
    dates = tuple(warm.closing_calendar(END).sessions_window(END, -300).date)
    spy = {d: 200. + j + j % 7 for j, d in enumerate(dates)}
    bars = tuple(warm.Observation(session=str(day), raw_close="70", volume=1e6,
                                  signal_close=100. + i + i % 3) for i, day in enumerate(dates))
    basket = {str(i): warm.History(f"A{i}", f"I{i}", "Common Stock", dates[0], bars) for i in range(26)}
    return spy, basket


def test_complete_start_plans_once_and_excludes_an_incomplete_history(disposable_database):
    spy, histories = panel()
    # With identical scores the lexicographically last symbol is outside the cohort.
    bars = histories["9"].bars
    histories["9"] = replace(histories["9"], bars=(*bars[:-2], None, bars[-1]))
    histories["reused"] = replace(histories["0"], ticker="REBORN", first=END)
    seed, leaders = warm.warmup(END, spy, histories, D(125000))
    assert len(leaders.levels) == 41 and len(seed.prior.history) == 4
    assert seed.signals.recent_r40 == pytest.approx(bars[-1].signal_close / bars[-41].signal_close - 1)
    assert not {"9", "reused"} & seed.market.securities.keys()
    assert seed.signals.spy_r20 == pytest.approx(spy[END] / list(spy.values())[-21] - 1)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        initialize(db)
        raw = canonical_json(seed.model_dump(mode="json"))
        saved = v3_cycle.project(db, raw)
        assert saved == v3_cycle.project(db, raw)
        assert len(saved["plan"]["shadow_book"]["entries"]) == 20
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (0,)


def test_gaps_stale_bars_and_unavailable_leaders_cannot_be_silently_skipped():
    spy, histories = panel()
    bad = spy.copy()
    del bad[next(iter(spy))]
    with pytest.raises(ValueError, match="300 consecutive"):
        warm.warmup(END, bad, histories, D(50000))
    original = histories["0"]
    bars = original.bars
    histories["0"] = replace(original, bars=(*bars[1:], bars[-1]))
    with pytest.raises(ValueError, match="misaligned"):
        warm.warmup(END, spy, histories, D(50000))
    histories["0"] = replace(original, bars=(*bars[:-1], None))
    with pytest.raises(ValueError, match="leadership mark"):
        warm.warmup(END, spy, histories, D(50000))
