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


@pytest.fixture
def cash_dividend(baseline):
    calendar, _, previous, market, flags = baseline
    announcement = {"id": "cf5cf094-8728-45e3-a8e2-1250744fa0a3", "ex_date": str(SESSION), "payable_date": "2026-12-15",
                    "ca_type": "dividend", "ca_sub_type": "cash", "cash": "0.27", "old_rate": "1", "new_rate": "1",
                    "initiating_symbol": "BBB", "target_symbol": "BBB", "initiating_original_cusip": "037833100",
                    "target_original_cusip": "037833100"}
    processed = {"symbol": "BBB", "cusip": "037833100", "rate": Decimal("0.27"), "ex_date": str(SESSION),
                 "payable_date": "2026-12-15"}
    flags["announcements"] = [announcement]
    flags["actions"] = {"cash_dividends": [processed]}
    return calendar, previous, market, flags, announcement, processed


def test_paper_dividend_reuses_both_sources_from_price_refresh(cash_dividend):
    calendar, previous, market, _, _, _ = cash_dividend
    publish_window(previous.parent, SESSION, calendar, AFTER_CLOSE, market=market)
    events = market.paper_dividend_announcements({"AAA", "BBB"}, PREVIOUS, SESSION)
    market.verify_paper_dividends({"AAA", "BBB"}, PREVIOUS, SESSION, events)
    assert set(events) == {"BBB"} and events["BBB"].cash_per_share == Decimal("0.27")
    assert events["BBB"].cusip == "037833100" and market._get_json.call_count == 4


@pytest.mark.parametrize("defect", ["rate", "cusip", "duplicate", "currency", "past", "structural", "anonymous", "anonymous-no-id"])
def test_paper_dividend_blocks_incomplete_or_structural_evidence(cash_dividend, defect):
    _, _, market, flags, announcement, processed = cash_dividend
    reason = "PAPER_DIVIDEND_EVIDENCE_INCOMPLETE"
    if defect == "rate":
        processed["rate"] = Decimal("0.28")
    elif defect == "cusip":
        announcement["target_original_cusip"] = "123456789"
    elif defect == "duplicate":
        flags["announcements"].append(announcement.copy())
    elif defect == "currency":
        processed["currency"] = "EUR"
    elif defect == "past":
        processed["ex_date"] = PREVIOUS.isoformat()
        flags["announcements"] = []
    elif defect == "structural":
        announcement.update(ca_type="split", ca_sub_type="reverse_split")
        reason = "CORPORATE_ACTIONS_UNSUPPORTED"
    else:
        announcement.update(initiating_symbol="", target_symbol=None, ca_type="spinoff")
        reason = "ALPACA_ACTION_IDENTITY_UNRESOLVED"
        if defect == "anonymous-no-id":
            del announcement["id"]
            reason = "ALPACA_DATA_INVALID_RESPONSE"
    with pytest.raises(PlanningRefused) as refused:
        events = market.paper_dividend_announcements({"AAA", "BBB"}, PREVIOUS, SESSION)
        market.verify_paper_dividends({"AAA", "BBB"}, PREVIOUS, SESSION, events)
    assert refused.value.reason == reason
    if defect == "anonymous":
        assert announcement["id"] in str(refused.value)
        assert str(SESSION) in str(refused.value)


def test_same_ex_date_processing_rows_share_one_capture_lookup(cash_dividend):
    _, _, market, flags, announcement, processed = cash_dividend
    old = {**announcement, "ex_date": PREVIOUS.isoformat()}
    alternate = {**old, "id": "be3c368a-4c7c-4384-808e-f02c9f5a8afe", "initiating_symbol": "AAA",
                 "target_symbol": "AAA", "initiating_original_cusip": "876543219", "target_original_cusip": "876543219"}
    earlier = date(2026, 11, 25)
    flags["announcements"] = [old, alternate]
    captured = market.paper_dividend_announcements({"AAA", "BBB"}, earlier, PREVIOUS)
    flags["announcements"] = []
    old_row = {**processed, "ex_date": PREVIOUS.isoformat()}
    alternate_row = {**old_row, "symbol": "AAA", "cusip": "876543219"}
    flags["actions"] = {"cash_dividends": [old_row, alternate_row]}
    lookup = Mock(return_value=captured)
    current = market.paper_dividend_announcements({"AAA", "BBB"}, PREVIOUS, SESSION)
    market.verify_paper_dividends({"AAA", "BBB"}, PREVIOUS, SESSION, current, retained=lookup)
    lookup.assert_called_once_with(PREVIOUS)
    assert current == {}
