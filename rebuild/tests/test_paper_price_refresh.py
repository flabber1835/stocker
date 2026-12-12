from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from decimal import Decimal
import json
from unittest.mock import Mock

import pytest

from stocker_batch.alpaca_data import MarketData
from stocker_batch.paper_price_refresh import publish_window
from stocker_batch.planning import PlanningRefused, closing_calendar

SESSION = date(2026, 11, 30)
PREVIOUS = date(2026, 11, 27)
AFTER_CLOSE = datetime(2026, 11, 30, 21, 16, tzinfo=timezone.utc)


@pytest.fixture
def baseline(tmp_path, monkeypatch):
    calendar = closing_calendar(SESSION)
    dates = list(calendar.sessions_window(PREVIOUS, -127).strftime("%Y-%m-%d"))
    history = [{"session": day, "raw_close": "100", "signal_close": 99, "volume": 1000000} for day in dates]
    previous = tmp_path / f"{PREVIOUS}.json"
    previous.write_text(json.dumps({
        "schema": "stocker.paper-price-window/1", "session": PREVIOUS.isoformat(),
        "securities": {
            "1": {"ticker": "AAA", "issuer_id": "I1", "category": "Domestic Common Stock",
                  "first_session": dates[0], "bars": history},
            "2": {"ticker": "BBB", "issuer_id": "I2", "category": "Domestic Common Stock",
                  "first_session": dates[0], "bars": history},
            "3": {"ticker": "AAA", "issuer_id": "OLD", "category": "Domestic Common Stock",
                  "first_session": dates[0], "last_session": PREVIOUS.isoformat(), "bars": history},
        },
    }))
    monkeypatch.setenv("STOCKER_ALPACA_PAPER_KEY_ID", "test-key")
    monkeypatch.setenv("STOCKER_ALPACA_PAPER_SECRET_KEY", "test-secret")
    market = MarketData()
    flags = {}

    def provider(origin, path, params):
        if path == "/v2/corporate_actions/announcements":
            return flags.get("announcements", [])
        if path == "/v1/corporate-actions":
            assert params["symbols"] == "AAA,BBB"
            return {"corporate_actions": flags.get("actions", {}), "next_page_token": None}
        assert path == "/v2/stocks/bars"
        assert params["feed"] == "sip" and params["asof"] == SESSION.isoformat()
        adjustment = params["adjustment"]
        row = {"t": flags.get("time", f"{SESSION}T05:00:00Z"),
               "c": Decimal("120.25") if adjustment == "raw" else Decimal("119.5"),
               "v": flags.get("volume", Decimal(800000)), "o": Decimal(111)}
        return {"bars": {symbol: [row] for symbol in params["symbols"].split(",") if symbol != flags.get("missing")},
                "next_page_token": flags.get("page")}

    monkeypatch.setattr(market, "_get_json", Mock(side_effect=provider))
    return calendar, dates, previous, market, flags


def test_publish_window_rolls_and_reuses_one_market_fetch(baseline):
    calendar, dates, previous, market, _ = baseline
    original = previous.read_bytes()
    with ThreadPoolExecutor(max_workers=2) as pool:
        workers = [pool.submit(publish_window, previous.parent, SESSION, calendar, AFTER_CLOSE, market=market) for _ in range(2)]
        first, second = [worker.result(timeout=10) for worker in workers]
    assert sorted([first[1], second[1]]) == [False, True]
    assert first[0] == second[0] and market._get_json.call_count == 4
    window = first[0]
    assert [bar.session.isoformat() for bar in window.securities["1"].bars] == [*dates[1:], SESSION.isoformat()]
    bar = window.securities["1"].bars[-1]
    assert (bar.raw_close, bar.signal_close, bar.volume) == (Decimal("120.25"), 119.5, 800000)
    assert window.securities["3"].bars[-1].session == PREVIOUS
    assert previous.read_bytes() == original

    market.check_actions("AAA", PREVIOUS, SESSION)
    closes, opens = market.session_prices("AAA", SESSION, "raw", close_time=calendar.session_close(SESSION).to_pydatetime(),
                                         opening_symbols=("AAA",))
    assert closes == {"AAA": Decimal("120.25")} and opens == {"AAA": Decimal(111)}
    assert market._get_json.call_count == 4


@pytest.mark.parametrize(("flag", "value", "reason"), [
    ("missing", "BBB", "ALPACA_BARS_INCOMPLETE"),
    ("time", f"{PREVIOUS}T05:00:00Z", "ALPACA_BAR_SESSION_MISMATCH"),
    ("page", "unfinished-page", "ALPACA_DATA_INCOMPLETE"),
    ("volume", "invalid", "ALPACA_DATA_INVALID_RESPONSE"),
    ("actions", {"splits": [{"symbol": "AAA"}]}, "CORPORATE_ACTIONS_UNSUPPORTED"),
])
def test_failed_refresh_does_not_publish_a_partial_window(baseline, flag, value, reason):
    calendar, _, previous, market, flags = baseline
    original = previous.read_bytes()
    flags[flag] = value
    with pytest.raises(PlanningRefused) as refused:
        publish_window(previous.parent, SESSION, calendar, AFTER_CLOSE, market=market)
    assert refused.value.reason == reason
    assert sorted(previous.parent.glob("*.json")) == [previous]
    assert previous.read_bytes() == original


def test_refresh_waits_for_sip_and_requires_the_previous_exchange_session(baseline):
    calendar, _, previous, market, _ = baseline
    with pytest.raises(PlanningRefused) as not_ready:
        publish_window(previous.parent, SESSION, calendar, AFTER_CLOSE.replace(minute=14), market=market)
    assert not_ready.value.reason == "ALPACA_CLOSE_NOT_READY"
    previous.unlink()
    with pytest.raises(PlanningRefused) as no_previous:
        publish_window(previous.parent, SESSION, calendar, AFTER_CLOSE, market=market)
    assert no_previous.value.reason == "PAPER_RANKING_WINDOW_MISSING"
    market._get_json.assert_not_called()


@pytest.mark.parametrize("source", ["bars-actions", "Dividend", "dividend"])
def test_unrelated_cash_dividend_updates_prices_but_blocks_affected_book(baseline, source):
    calendar, _, previous, market, flags = baseline
    if source == "bars-actions":
        flags["actions"] = {"cash_dividends": [{"symbol": "BBB"}]}
    else:
        flags["announcements"] = [{"ca_type": source, "ca_sub_type": "cash", "cash": "0.27",
                                  "old_rate": "1", "new_rate": "1", "initiating_symbol": "BBB",
                                  "target_symbol": "BBB"}]
    _, created = publish_window(previous.parent, SESSION, calendar, AFTER_CLOSE, market=market)
    assert created
    market.check_actions("AAA", PREVIOUS, SESSION)
    with pytest.raises(PlanningRefused) as refused:
        market.check_actions("AAA,BBB", PREVIOUS, SESSION)
    assert refused.value.reason == "CORPORATE_ACTIONS_UNSUPPORTED"
    assert market._get_json.call_count == 4
