from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from io import BytesIO
import json
import sys
from threading import Event
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import psycopg
from psycopg.conninfo import make_conninfo
import pytest

from stocker_batch import alpaca_close, alpaca_data, postgres
from stocker_batch.__main__ import main
from stocker_batch.alpaca_paper import PAPER_BINDINGS

SESSION = "2026-11-27"
TARGET = "2026-11-30"
BAR_TIME = "2026-11-27T05:00:00Z"


@pytest.fixture
def capture(disposable_database, monkeypatch, tmp_path):
    with psycopg.connect(disposable_database) as connection:
        postgres.initialize(connection)
    monkeypatch.setenv("STOCKER_PLANNING_DSN", disposable_database)
    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-11-27T18:15:00Z"))
    for name in PAPER_BINDINGS[:2]:
        monkeypatch.setenv(name, "fake-data-key")

    position = {"shares": "0.5", "peak_signal_close": "705", "sessions_held": 5, "review_completed": False}
    prior = {
        "session": "2026-11-25", "cash": "1000", "receivables": "0", "peak_nav": "1675",
        "controller_mode": "full-risk-no-episode", "pending_intents": [],
        "positions": {"SPY": position, "QQQ": {**position, "peak_signal_close": "640"}},
    }
    path = tmp_path / "prior-state.json"
    path.write_text(json.dumps(prior))
    responses = {
        "actions": {"corporate_actions": {}, "next_page_token": None},
        "raw": {"bars": {"SPY": [{"t": BAR_TIME, "c": 700}], "QQQ": [{"t": BAR_TIME, "c": 632.5}]},
                "next_page_token": None},
        "split": {"bars": {"SPY": [{"t": BAR_TIME, "c": 700}], "QQQ": [{"t": BAR_TIME, "c": 632.5}]},
                  "next_page_token": None},
    }

    def respond(request, *, timeout):
        url = urlparse(request.full_url)
        assert request.get_method() == "GET" and url.netloc == "data.alpaca.markets"
        response = "actions" if url.path == "/v1/corporate-actions" else parse_qs(url.query)["adjustment"][0]
        return BytesIO(json.dumps(responses[response]).encode())

    opener = Mock()
    opener.open.side_effect = respond
    monkeypatch.setattr(alpaca_data, "build_opener", lambda handler: opener)
    return disposable_database, path, prior, responses, opener


def command(monkeypatch, capsys, path, *, session=SESSION, exit_code=0):
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "plan-alpaca-close", session, str(path)])
    assert main() == exit_code
    return json.loads(capsys.readouterr().out)


def published(dsn):
    with psycopg.connect(dsn) as connection:
        return connection.execute("""
            SELECT target_session::text, frozen_input, result
            FROM stocker_rebuild.close_runs WHERE target_session IS NOT NULL
        """).fetchall()


def test_real_close_freezes_inputs_and_reuses_the_original(capture, monkeypatch, capsys):
    dsn, path, prior, _, opener = capture
    result = command(monkeypatch, capsys, path)
    assert result["plan"]["target_session"] == TARGET
    assert result["plan"]["exits"] == {}
    assert result["plan"]["shadow_nav"] == "1666.25"
    expected = {
        "schema": "stocker.offline-close/1", "prior": prior,
        "snapshot": {"session": SESSION, "source": "alpaca-sip-close-v1", "corporate_actions": [],
                     "closes": {"SPY": {"raw": "700", "signal": "700"}, "QQQ": {"raw": "632.5", "signal": "632.5"}}},
    }
    assert published(dsn) == [(TARGET, expected, result)]

    urls = [urlparse(call.args[0].full_url) for call in opener.open.call_args_list]
    assert [url.path for url in urls] == ["/v1/corporate-actions", "/v2/stocks/bars", "/v2/stocks/bars"]
    assert parse_qs(urls[0].query) == {
        "symbols": ["QQQ,SPY"], "start": ["2026-11-26"], "end": [SESSION], "data_quality": ["all"],
    }
    for url, adjustment in zip(urls[1:], ("raw", "split"), strict=True):
        assert parse_qs(url.query) == {
            "symbols": ["QQQ,SPY"], "timeframe": ["1Day"], "start": [f"{SESSION}T00:00:00-05:00"],
            "end": [f"{SESSION}T18:00:00+00:00"], "feed": ["sip"], "adjustment": [adjustment], "asof": [SESSION],
        }

    for name in PAPER_BINDINGS[:2]:
        monkeypatch.delenv(name)
    monkeypatch.setattr(postgres, "plan_close", Mock(side_effect=AssertionError("unexpected replanning")))
    path.write_text(json.dumps(prior, sort_keys=True, indent=2))
    with monkeypatch.context() as guard:
        guard.setenv("STOCKER_PLANNING_DSN", make_conninfo(dsn, options="-c default_transaction_read_only=on"))
        assert command(guard, capsys, path) == result
    assert opener.open.call_count == 3

    path.write_text(json.dumps({**prior, "cash": "1001"}))
    assert command(monkeypatch, capsys, path, exit_code=1)["reason"] == "SESSION_ALREADY_PLANNED"
    assert opener.open.call_count == 3
    assert published(dsn) == [(TARGET, expected, result)]


@pytest.mark.parametrize(("endpoint", "field", "replacement", "reason"), [
    ("raw", "bars", {"SPY": [{"t": BAR_TIME, "c": 700}]}, "ALPACA_BARS_INCOMPLETE"),
    ("split", "bars", {"SPY": [{"t": "2026-11-25T05:00:00Z", "c": 700}],
                       "QQQ": [{"t": BAR_TIME, "c": 632.5}]}, "ALPACA_BAR_SESSION_MISMATCH"),
    ("split", "bars", {"SPY": [{"t": BAR_TIME, "c": 701}],
                       "QQQ": [{"t": BAR_TIME, "c": 632.5}]}, "ALPACA_SPLIT_BASIS_UNSUPPORTED"),
    ("actions", "corporate_actions", {"cash_dividends": [{"symbol": "SPY"}]}, "CORPORATE_ACTIONS_UNSUPPORTED"),
    ("actions", "next_page_token", "unread-page", "ALPACA_DATA_INCOMPLETE"),
])
def test_incomplete_provider_input_can_retry(capture, monkeypatch, capsys, endpoint, field, replacement, reason):
    dsn, path, _, responses, opener = capture
    original = responses[endpoint][field]
    responses[endpoint][field] = replacement
    blocked = command(monkeypatch, capsys, path, exit_code=1)
    assert blocked["reason"] == reason
    assert published(dsn) == []
    if endpoint == "actions":
        assert opener.open.call_count == 1

    responses[endpoint][field] = original
    result = command(monkeypatch, capsys, path)
    assert result["request_id"] != blocked["request_id"]
    assert len(published(dsn)) == 1


def test_starts_only_after_the_early_close_and_sip_delay(capture, monkeypatch, capsys):
    dsn, path, _, _, opener = capture
    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-11-27T18:14:59Z"))
    blocked = command(monkeypatch, capsys, path, exit_code=1)
    assert blocked["reason"] == "ALPACA_CLOSE_NOT_READY"
    assert command(monkeypatch, capsys, path, session="2026-11-26", exit_code=1)["reason"] == "INVALID_SESSION"
    assert published(dsn) == []
    opener.open.assert_not_called()


def test_manual_input_cannot_claim_real_data_provenance(capture, monkeypatch, capsys):
    dsn, path, prior, _, opener = capture
    manual = path.with_name("claimed-capture.json")
    manual.write_text(json.dumps({
        "schema": "stocker.offline-close/1", "prior": prior,
        "snapshot": {"session": SESSION, "source": "alpaca-sip-close-v1", "corporate_actions": [],
                     "closes": {"SPY": {"raw": "700", "signal": "700"}, "QQQ": {"raw": "632.5", "signal": "632.5"}}},
    }))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "plan-close", str(manual)])
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "ALPACA_ACQUISITION_REQUIRED"
    assert published(dsn) == []
    opener.open.assert_not_called()
    assert command(monkeypatch, capsys, path)["status"] == "planned"


def test_concurrent_capture_reads_each_endpoint_once(capture, monkeypatch):
    dsn, path, _, _, opener = capture
    provider_started, second_worker_arrived, finish_first = Event(), Event(), Event()
    respond = opener.open.side_effect
    real_lock = postgres.lock_close_session

    def paused_provider(request, *, timeout):
        if not provider_started.is_set():
            provider_started.set()
            assert finish_first.wait(10)
        return respond(request, timeout=timeout)

    def observe_lock(connection, target):
        if connection.info.parameter_status("application_name") == "second":
            second_worker_arrived.set()
        real_lock(connection, target)

    opener.open.side_effect = paused_provider
    monkeypatch.setattr(alpaca_close, "lock_close_session", observe_lock)

    def run(name):
        with psycopg.connect(dsn, application_name=name) as connection:
            return alpaca_close.run_alpaca_close(connection, date.fromisoformat(SESSION), path.read_bytes())

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(run, "first")
        try:
            assert provider_started.wait(10)
            with psycopg.connect(dsn) as observer:
                grabbed = observer.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", (
                    postgres.CLOSE_SESSION_LOCK, date.fromisoformat(TARGET).toordinal(),
                )).fetchone()[0]
                assert not grabbed
            second = pool.submit(run, "second")
            assert second_worker_arrived.wait(10)
        finally:
            finish_first.set()
        assert second.result(timeout=10) == first.result(timeout=10)
    assert opener.open.call_count == 3
    assert len(published(dsn)) == 1
