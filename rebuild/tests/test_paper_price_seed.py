from datetime import date, datetime, time, timezone
from decimal import Decimal
import json
import sys
from unittest.mock import Mock

import pytest

from stocker_batch.__main__ import main
from stocker_batch.alpaca_data import DATA_ORIGIN, MARKET_ZONE, MarketData
from stocker_batch.paper_bootstrap import bootstrap_ranking, prepare_bootstrap
from stocker_batch.paper_price_seed import publish_seed
from stocker_batch.planning import PlanningRefused, closing_calendar
from stocker_batch.ranking_window import read_scheduled_window

SESSION = date(2026, 11, 30)
READY = datetime(2026, 11, 30, 21, 15, tzinfo=timezone.utc)


@pytest.fixture
def history(tmp_path, monkeypatch):
    axis = closing_calendar(SESSION).sessions_window(SESSION, -131).date.tolist()
    universe = tmp_path / "universe.json"
    universe.write_text(json.dumps({"schema": "stocker.paper-seed-universe/1", "securities": {
        "PERMANENT-1": {"ticker": "AAA", "issuer_id": "I1", "category": "Domestic Common Stock",
                        "first_session": axis[0].isoformat()},
        "PERMANENT-2": {"ticker": "IPO", "issuer_id": "I2", "category": "Domestic Common Stock",
                        "first_session": axis[-2].isoformat()},
    }}))
    monkeypatch.setenv("STOCKER_ALPACA_PAPER_KEY_ID", "test-key")
    monkeypatch.setenv("STOCKER_ALPACA_PAPER_SECRET_KEY", "test-secret")
    market = MarketData()
    flags = {}

    def row(day, price):
        timestamp = datetime.combine(day, time.min, MARKET_ZONE).astimezone(timezone.utc)
        return {"t": timestamp.isoformat(), "c": Decimal(price), "v": Decimal(910000)}

    def provider(origin, path, params):
        assert (origin, path) == (DATA_ORIGIN, "/v2/stocks/bars")
        assert (params["symbols"], params["feed"], params["asof"]) == ("AAA,IPO", "sip", "-")
        assert datetime.fromisoformat(params["start"]).date() == axis[0]
        assert datetime.fromisoformat(params["end"]).date() == axis[-1]
        raw = params["adjustment"] == "raw"
        if "page_token" not in params:
            return {"next_page_token": "next", "bars": {"AAA": [
                row(day, 400 if raw else 100) for day in axis[:120]
            ]}}
        last_dates = axis[120:]
        if flags.get("duplicate"):
            last_dates = axis[119:]
        if flags.get("missing") and not raw:
            last_dates = last_dates[:-1]
        return {"next_page_token": "next" if flags.get("cycle") else None, "bars": {
            "AAA": [row(day, (400 if day < axis[-2] else 200) if raw else 100) for day in last_dates],
            "IPO": [row(day, 80) for day in axis[-3:]],
        }}

    monkeypatch.setattr(market, "_get_json", Mock(side_effect=provider))
    return axis, universe, tmp_path / "seed", market, flags


def test_seed_reads_one_range_and_prepares_the_five_windows(history, monkeypatch, capsys):
    axis, universe, directory, market, _ = history
    monkeypatch.setattr("stocker_batch.paper_price_seed.MarketData", lambda: market)
    monkeypatch.setattr("stocker_batch.alpaca_close.utcnow", lambda: READY)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "seed-paper-prices", str(SESSION), str(universe), str(directory)])
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "published"
    assert sorted(path.stem for path in directory.glob("*.json") if not path.name.startswith(".")) == [str(day) for day in axis[-5:]]
    oldest = read_scheduled_window(directory / f"{axis[-5]}.json", axis[-5])
    latest = read_scheduled_window(directory / f"{SESSION}.json", SESSION)
    assert [bar.session for bar in oldest.securities["PERMANENT-1"].bars] == axis[:127]
    assert [bar.session for bar in latest.securities["PERMANENT-1"].bars] == axis[4:]
    assert oldest.securities["PERMANENT-1"].bars[0].signal_close == 400
    assert latest.securities["PERMANENT-1"].bars[0].signal_close == 200
    assert latest.securities["PERMANENT-1"].bars[0].raw_close == Decimal(400)
    assert [bar.session for bar in latest.securities["PERMANENT-2"].bars] == axis[-2:]
    package = prepare_bootstrap(SESSION, None, directory, cash_usd="125000")
    assert [order.session for order in bootstrap_ranking(package).previous] == [day.isoformat() for day in axis[-5:-1]]

    assert main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "reused"
    assert market._get_json.call_count == 4
    data = json.loads(universe.read_bytes())
    data["securities"]["PERMANENT-1"]["issuer_id"] = "DIFFERENT"
    universe.write_text(json.dumps(data))
    assert main() == 1
    assert json.loads(capsys.readouterr().err)["reason"] == "PAPER_SEED_DIRECTORY_CONFLICT"
    assert market._get_json.call_count == 4


@pytest.mark.parametrize(("flag", "reason"), [
    ("missing", "ALPACA_BARS_INCOMPLETE"),
    ("cycle", "ALPACA_DATA_INCOMPLETE"),
    ("duplicate", "ALPACA_BAR_SESSION_MISMATCH"),
])
def test_incomplete_provider_history_does_not_publish(history, flag, reason):
    _, universe, directory, market, flags = history
    flags[flag] = True
    with pytest.raises(PlanningRefused) as refused:
        publish_seed(SESSION, universe, directory, READY, market=market)
    assert refused.value.reason == reason
    assert not directory.exists()


def test_seed_refuses_invalid_identity_and_unfinished_session_before_fetch(history):
    _, universe, directory, market, _ = history
    with pytest.raises(PlanningRefused) as early:
        publish_seed(SESSION, universe, directory, READY.replace(minute=14), market=market)
    assert early.value.reason == "ALPACA_CLOSE_NOT_READY"
    universe.write_text(universe.read_text().replace('"IPO"', '"AAA"'))
    with pytest.raises(PlanningRefused) as ambiguous:
        publish_seed(SESSION, universe, directory, READY, market=market)
    assert ambiguous.value.reason == "PAPER_SEED_UNIVERSE_INVALID"
    market._get_json.assert_not_called()
    assert not directory.exists()
