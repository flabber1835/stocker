from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from stocker_batch import rc1_prices
from stocker_batch.planning import PlanningRefused
from test_v3_warmup import END

NOW = datetime(2026, 12, 8, 21, 15, tzinfo=timezone.utc)


def prices(symbols, days, mode, close):
    assert close.hour == 21
    price = Decimal(dict(raw="10", split="5", all="500")[mode])
    return {s: {day: dict(o=price, c=price, v=Decimal(200)) for day in days} for s in symbols}


def test_literal_history_preserves_gaps_and_reuses_successful_batches(tmp_path):
    def partial(symbols, days, mode, close):
        rows = prices(symbols, days, mode, close)
        if "ABC" in symbols:
            del rows["ABC"][days[5]]
        return rows
    source = Mock()
    source.historical_rows.side_effect = partial
    def capture():
        return rc1_prices.capture(tmp_path, source, END, {"ABC"}, NOW, initial=True)
    saved = capture()
    assert len(saved.spy) == 300 and saved.spy[END] == 500
    assert saved.equities["ABC"].bars[5] is None
    assert saved.equities["ABC"].signal_open == 5 and saved.equities["BIL"].raw_open == 10
    assert saved == capture()
    assert source.historical_rows.call_count == 3
    first, second = tmp_path.glob("*.gz")
    first.write_bytes(second.read_bytes())
    with pytest.raises(PlanningRefused):
        capture()
    assert source.historical_rows.call_count == 3


def test_late_close_and_incomplete_domains_never_publish(tmp_path):
    source = Mock()
    def call(now=NOW):
        return rc1_prices.capture(tmp_path, source, END, {"ABC"}, now, initial=False)
    with pytest.raises(PlanningRefused):
        call(NOW.replace(minute=14))
    source.historical_rows.assert_not_called()
    def bad(symbols, days, mode, close):
        rows = prices(symbols, days, mode, close)
        if mode == "split":
            rows["ABC"].clear()
        return rows
    source.historical_rows.side_effect = bad
    with pytest.raises(PlanningRefused):
        call()
    source.historical_rows.side_effect = prices
    assert call().sessions == (END,)
    assert [c.args[2] for c in source.historical_rows.call_args_list] == ["all", "raw", "split", "raw", "split"]


@pytest.mark.parametrize("symbol", ["SPY", "BIL"])
def test_incomplete_benchmark_or_bill_cannot_seed_the_journal(tmp_path, symbol):
    source = Mock()
    def missing(symbols, days, mode, close):
        rows = prices(symbols, days, mode, close)
        if symbol in rows:
            del rows[symbol][days[0]]
        return rows
    source.historical_rows.side_effect = missing
    with pytest.raises(PlanningRefused):
        rc1_prices.capture(tmp_path, source, END, {"ABC"}, NOW, initial=True)
