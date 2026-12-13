from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
import json
from os import EX_TEMPFAIL
from pathlib import Path
import sys
from threading import Event
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb
import pytest

from stocker_batch import (
    alpaca_close, alpaca_data, alpaca_paper, close_carry, execution, paper_bootstrap_start, paper_evening,
    paper_morning, planning, postgres, simulator,
)
from stocker_batch.__main__ import main
from stocker_batch.alpaca_paper import PAPER_BINDINGS

from cli_helpers import crash_morning, run

SESSION = "2026-11-27"
TARGET = "2026-11-30"
BAR_TIME = "2026-11-27T05:00:00Z"
PAPER_FILLED_AT = f"{TARGET}T14:31:30Z"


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
        "announcements": [{"initiating_symbol": "OTHER", "ex_date": SESSION}],
        "raw": {"bars": {"SPY": [{"t": BAR_TIME, "c": 700}], "QQQ": [{"t": BAR_TIME, "c": 632.5}]},
                "next_page_token": None},
        "split": {"bars": {"SPY": [{"t": BAR_TIME, "c": 700}], "QQQ": [{"t": BAR_TIME, "c": 632.5}]},
                  "next_page_token": None},
    }

    def respond(request, *, timeout):
        url = urlparse(request.full_url)
        assert request.get_method() == "GET"
        if url.path == "/v2/corporate_actions/announcements":
            assert url.netloc == "paper-api.alpaca.markets"
            response = "announcements"
        else:
            assert url.netloc == "data.alpaca.markets"
            response = "actions" if url.path == "/v1/corporate-actions" else parse_qs(url.query)["adjustment"][0]
        return BytesIO(json.dumps(responses[response]).encode())

    opener = Mock()
    opener.open.side_effect = respond
    monkeypatch.setattr(alpaca_data, "build_opener", lambda handler: opener)
    return disposable_database, path, prior, responses, opener


def command(monkeypatch, capsys, path=None, *, session=SESSION, exit_code=0, paper=False, admission=None, ranking=None):
    args = ["stocker_batch", "plan-alpaca-close"]
    if paper:
        args.append("--paper")
    if admission is not None:
        args.extend(("--admission", admission))
    if ranking is not None:
        args.extend(("--ranking", str(ranking)))
    args.append(session)
    if path is not None:
        args.append(str(path))
    monkeypatch.setattr(sys, "argv", args)
    assert main() == exit_code
    return json.loads(capsys.readouterr().out)


def published(dsn):
    with psycopg.connect(dsn) as connection:
        return connection.execute("""
            SELECT target_session::text, frozen_input, result
            FROM stocker_rebuild.close_runs WHERE target_session IS NOT NULL
        """).fetchall()


def next_ranking(frame):
    updated = deepcopy(frame)
    updated["session"] = TARGET
    updated["previous"] = [*updated["previous"][1:], {"session": SESSION, "order": ["A", "B", "C", "D"]}]
    return updated


def scope_market_bars(market):
    respond = market.open.side_effect

    def scoped(request, *, timeout):
        response = respond(request, timeout=timeout)
        url = urlparse(request.full_url)
        if url.path != "/v2/stocks/bars":
            return response
        payload = json.load(response)
        symbols = parse_qs(url.query)["symbols"][0].split(",")
        payload["bars"] = {symbol: payload["bars"][symbol] for symbol in symbols}
        return BytesIO(json.dumps(payload).encode())

    market.open.side_effect = scoped


def price_requests(market, first_call):
    requests = [urlparse(call.args[0].full_url) for call in market.open.call_args_list[first_call:]]
    params = [parse_qs(url.query) for url in requests if url.path == "/v2/stocks/bars"]
    return [(values["adjustment"][0], values["symbols"][0]) for values in params]


def test_real_close_freezes_inputs_and_reuses_the_original(capture, monkeypatch, capsys):
    dsn, path, prior, _, opener = capture
    result = command(monkeypatch, capsys, path)
    assert result["plan"]["target_session"] == TARGET
    assert result["plan"]["exits"] == {}
    assert result["plan"]["shadow_nav"] == "1666.25"
    expected = {
        "schema": "stocker.offline-close/1", "prior": prior,
        "snapshot": {"session": SESSION, "source": "alpaca-sip-close-v2", "corporate_actions": [],
                     "closes": {"SPY": {"raw": "700", "signal": "700"}, "QQQ": {"raw": "632.5", "signal": "632.5"}}},
    }
    assert published(dsn) == [(TARGET, expected, result)]

    urls = [urlparse(call.args[0].full_url) for call in opener.open.call_args_list]
    assert [url.path for url in urls] == [
        "/v1/corporate-actions", "/v2/corporate_actions/announcements", "/v2/stocks/bars", "/v2/stocks/bars",
    ]
    assert parse_qs(urls[0].query) == {
        "symbols": ["QQQ,SPY"], "start": ["2026-11-26"], "end": [SESSION], "data_quality": ["all"],
    }
    assert parse_qs(urls[1].query) == {
        "ca_types": ["dividend,split,merger,spinoff"], "since": ["2026-11-26"], "until": [SESSION],
        "date_type": ["ex_date"],
    }
    for url, adjustment in zip(urls[2:], ("raw", "split"), strict=True):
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
    assert opener.open.call_count == 4

    path.write_text(json.dumps({**prior, "cash": "1001"}))
    assert command(monkeypatch, capsys, path, exit_code=1)["reason"] == "SESSION_ALREADY_PLANNED"
    assert opener.open.call_count == 4
    assert published(dsn) == [(TARGET, expected, result)]


def test_real_close_plan_survives_an_opening_worker_crash(capture, monkeypatch, capsys):
    dsn, path, prior, _, opener = capture
    prior["positions"]["SPY"]["peak_signal_close"] = "1010"
    path.write_text(json.dumps(prior))

    with psycopg.connect(dsn) as connection:
        execution.initialize(connection)
        simulator.initialize(connection)
        connection.execute("INSERT INTO stocker_sim.positions VALUES ('SPY', 0.5), ('QQQ', 0.5)")
        connection.execute("INSERT INTO stocker_sim.quotes VALUES ('SPY', 701.20)")
        connection.execute("INSERT INTO stocker_sim.cash (balance) VALUES (800)")

    planned = command(monkeypatch, capsys, path)
    assert planned["plan"]["target_session"] == TARGET
    assert planned["plan"]["exits"] == {"SPY": "0.5"}
    assert opener.open.call_count == 4
    saved_close = published(dsn)
    assert len(saved_close) == 1 and saved_close[0][2] == planned

    plan_id = planned["request_id"]
    order_id = f"sim-{plan_id}"
    crash_morning(dsn, date.fromisoformat(TARGET), "sell_full_position")
    fills = "SELECT client_order_id, security_id, shares, proceeds FROM stocker_sim.fills"
    expected_fill = [(order_id, "SPY", Decimal("0.5"), Decimal("350.60"))]
    with psycopg.connect(dsn) as connection:
        assert connection.execute("""
            SELECT plan_request_id, client_order_id, result->>'status' FROM stocker_rebuild.open_intents
        """).fetchall() == [(plan_id, order_id, "unknown")]
        assert connection.execute(fills).fetchall() == expected_fill

    opener.open.side_effect = AssertionError("Close rerun requested Alpaca data")
    monkeypatch.setattr(postgres, "plan_close", Mock(side_effect=AssertionError("Close rerun recalculated the plan")))
    assert command(monkeypatch, capsys, path) == planned
    assert opener.open.call_count == 4

    lookup = Mock(wraps=execution.find_outcome)
    submit = Mock(side_effect=AssertionError("Restarted simulator submitted an order"))
    monkeypatch.setattr(execution, "find_outcome", lookup)
    monkeypatch.setattr(execution, "sell_full_position", submit)
    monkeypatch.setattr(execution, "buy_by_notional", submit)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "simulate-open", TARGET])
    assert main() == 0
    recovered = json.loads(capsys.readouterr().out)
    assert recovered == {
        "status": "reconciled", "target_session": TARGET, "plan_request_id": plan_id,
        "client_order_id": order_id, "security_id": "SPY", "shares": "0.5", "filled_shares": "0.5",
        "remaining_shares": "0", "filled_proceeds": "350.6",
    }

    monkeypatch.setenv("STOCKER_PLANNING_DSN", make_conninfo(dsn, options="-c default_transaction_read_only=on"))
    assert main() == 0
    assert json.loads(capsys.readouterr().out) == recovered
    lookup.assert_called_once()
    assert lookup.call_args.args[1] == order_id
    submit.assert_not_called()

    assert published(dsn) == saved_close
    with psycopg.connect(dsn) as connection:
        assert connection.execute(fills).fetchall() == expected_fill
        assert connection.execute("SELECT client_order_id FROM stocker_sim.order_ids").fetchall() == [(order_id,)]
        assert connection.execute("SELECT result FROM stocker_rebuild.open_intents").fetchall() == [(recovered,)]
        assert dict(connection.execute("SELECT security_id, shares FROM stocker_sim.positions")) == {
            "SPY": Decimal(0), "QQQ": Decimal("0.5"),
        }
        assert connection.execute("SELECT balance FROM stocker_sim.cash").fetchall() == [(Decimal("1150.60"),)]


def closing_bars(responses, session, *, spy, qqq):
    for adjustment in ("raw", "split"):
        responses[adjustment]["bars"] = {
            symbol: [{"t": f"{session}T05:00:00Z", "c": price}]
            for symbol, price in (("SPY", spy), ("QQQ", qqq))
        }


@pytest.fixture
def reconciled_exit(capture, monkeypatch, capsys):
    dsn, path, prior, responses, market = capture
    run(dsn, "init-db")
    prior["positions"]["SPY"]["peak_signal_close"] = "1010"
    path.write_text(json.dumps(prior))
    first = command(monkeypatch, capsys, path)
    assert first["plan"]["exits"] == {"SPY": "0.5"}
    with psycopg.connect(dsn) as connection:
        connection.execute("INSERT INTO stocker_sim.positions VALUES ('SPY', 0.5), ('QQQ', 0.5)")
        connection.execute("INSERT INTO stocker_sim.quotes VALUES ('SPY', 680)")
    settled = json.loads(run(dsn, "simulate-open", TARGET).stdout)
    assert settled["status"] == "reconciled" and settled["remaining_shares"] == "0"

    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-11-30T21:15:00Z"))
    closing_bars(responses, TARGET, spy=699.4, qqq=641)
    sold_bar = responses["raw"]["bars"]["SPY"][0]
    sold_bar.update(o=701.20, v=1000)
    return dsn, sold_bar, responses, market


@pytest.mark.parametrize("volume_fields", [{}, {"v": 0}], ids=["missing", "zero"])
def test_simulated_exit_needs_positive_session_volume(reconciled_exit, monkeypatch, capsys, volume_fields):
    dsn, sold_bar, _, market = reconciled_exit
    del sold_bar["v"]
    sold_bar.update(volume_fields)
    assert command(monkeypatch, capsys, session=TARGET, exit_code=1)["reason"] == "ALPACA_DATA_INVALID_RESPONSE"
    assert [target for target, _, _ in published(dsn)] == [TARGET]
    assert market.open.call_count == 7

    sold_bar["v"] = 1000
    assert command(monkeypatch, capsys, session=TARGET)["plan"]["shadow_cash"] == "1350.2494"
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT COUNT(*) FROM stocker_sim.fills").fetchone() == (1,)


def test_exit_close_rerun_rejects_changed_frozen_open(reconciled_exit, monkeypatch, capsys):
    dsn, _, _, market = reconciled_exit
    second = command(monkeypatch, capsys, session=TARGET)
    assert second["plan"]["shadow_cash"] == "1350.2494"
    update_open = """
        UPDATE stocker_rebuild.close_runs
        SET frozen_input = jsonb_set(frozen_input, '{opening_exit,raw_open}', %s)
        WHERE request_id = %s
    """
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute(update_open, (Jsonb("900"), second["request_id"]))
        monkeypatch.setattr(postgres, "plan_close", Mock(side_effect=AssertionError("Close rerun recalculated the sale")))
        assert command(monkeypatch, capsys, session=TARGET, exit_code=1)["reason"] == "CLOSE_FINGERPRINT_MISMATCH"

        connection.execute(update_open, (Jsonb("701.2"), second["request_id"]))
    monkeypatch.setenv("STOCKER_PLANNING_DSN", make_conninfo(dsn, options="-c default_transaction_read_only=on"))
    assert command(monkeypatch, capsys, session=TARGET) == second
    assert market.open.call_count == 8


def test_close_rejects_saved_cash_that_credits_the_exit_twice(reconciled_exit, monkeypatch, capsys):
    dsn, _, responses, market = reconciled_exit
    second = command(monkeypatch, capsys, session=TARGET)
    next_open = second["plan"]["target_session"]
    assert json.loads(run(dsn, "simulate-open", next_open).stdout)["status"] == "no_trade"
    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-12-01T21:15:00Z"))
    for adjustment in ("raw", "split"):
        responses[adjustment]["bars"] = {"QQQ": [{"t": "2026-12-01T05:00:00Z", "c": 642}]}
    update_cash = """
        UPDATE stocker_rebuild.close_runs SET result = jsonb_set(result, '{plan,shadow_cash}', %s)
        WHERE request_id = %s
    """
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute(update_cash, (Jsonb("1700.4988"), second["request_id"]))
        assert command(monkeypatch, capsys, session=next_open, exit_code=1)["reason"] == "PRIOR_CLOSE_CASH_MISMATCH"
        assert market.open.call_count == 8
        assert {target for target, _, _ in published(dsn)} == {TARGET, next_open}

        connection.execute(update_cash, (Jsonb("1350.2494"), second["request_id"]))
    assert command(monkeypatch, capsys, session=next_open)["plan"]["shadow_cash"] == "1350.2494"


def test_simulated_full_exit_carries_canonical_proceeds_into_the_next_close(capture, monkeypatch, capsys):
    dsn, path, prior, responses, market = capture
    run(dsn, "init-db")
    prior["positions"]["SPY"]["peak_signal_close"] = "1010"
    path.write_text(json.dumps(prior))
    first = command(monkeypatch, capsys, path)
    assert first["plan"]["exits"] == {"SPY": "0.5"}
    assert first["plan"]["target_session"] == TARGET
    with psycopg.connect(dsn) as connection:
        connection.execute("INSERT INTO stocker_sim.positions VALUES ('SPY', 0.5), ('QQQ', 0.5)")
        connection.execute("INSERT INTO stocker_sim.quotes VALUES ('SPY', 680)")
        connection.execute("INSERT INTO stocker_sim.cash (balance) VALUES (800)")

    next_open = "2026-12-01"
    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-11-30T21:15:00Z"))
    closing_bars(responses, TARGET, spy=699.4, qqq=641)
    responses["raw"]["bars"]["SPY"][0]["v"] = 1000
    assert command(monkeypatch, capsys, session=TARGET, exit_code=1)["reason"] == "OPENING_EXIT_UNCONFIRMED"
    crash_morning(dsn, date.fromisoformat(TARGET), "sell_full_position")
    assert command(monkeypatch, capsys, session=TARGET, exit_code=1)["reason"] == "OPENING_EXIT_UNCONFIRMED"

    settled = json.loads(run(dsn, "simulate-open", TARGET).stdout)
    assert settled["status"] == "reconciled" and settled["client_order_id"] == f"sim-{first['request_id']}"
    assert settled["filled_proceeds"] == "340"
    with psycopg.connect(dsn, autocommit=True) as connection:
        set_intent = "UPDATE stocker_rebuild.open_intents SET result = %s WHERE client_order_id = %s"
        partial = {**settled, "status": "partial", "filled_shares": "0.25", "remaining_shares": "0.25"}
        connection.execute(set_intent, (Jsonb(partial), settled["client_order_id"]))
        assert command(monkeypatch, capsys, session=TARGET, exit_code=1)["reason"] == "OPENING_EXIT_UNCONFIRMED"
        connection.execute(set_intent, (Jsonb(settled), settled["client_order_id"]))
    assert market.open.call_count == 4
    assert [target for target, _, _ in published(dsn)] == [TARGET]

    missing_open = command(monkeypatch, capsys, session=TARGET, exit_code=1)
    assert missing_open["reason"] == "ALPACA_DATA_INVALID_RESPONSE"
    assert market.open.call_count == 7
    responses["raw"]["bars"]["SPY"][0]["o"] = 701.20
    second = command(monkeypatch, capsys, session=TARGET)
    assert second["plan"]["target_session"] == next_open and second["plan"]["exits"] == {}
    # legacy-paper-v1 apply_exit and the SELL ledger event, Owned55 configuration.
    assert second["plan"]["shadow_cash"] == "1350.2494"
    assert second["plan"]["shadow_nav"] == "1670.7494"
    assert second["plan"]["holdings"] == {"QQQ": {"shares": "0.5", "peak_signal_close": "641", "sessions_held": 7}}
    saved = {target: snapshot for target, snapshot, _ in published(dsn)}[next_open]
    assert saved["prior_plan_id"] == first["request_id"]
    assert saved["opening_exit"] == {"security_id": "SPY", "raw_open": "701.2"}
    assert saved["prior"]["cash"] == "1000" and saved["prior"]["receivables"] == "0"

    with monkeypatch.context() as guard:
        guard.setattr(postgres, "plan_close", Mock(side_effect=AssertionError("Rerun recalculated the sale")))
        guard.setenv("STOCKER_PLANNING_DSN", make_conninfo(dsn, options="-c default_transaction_read_only=on"))
        assert command(guard, capsys, session=TARGET) == second
    assert market.open.call_count == 11

    # The following no-trade close retains the credited cash exactly once.
    assert json.loads(run(dsn, "simulate-open", next_open).stdout)["status"] == "no_trade"
    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-12-01T21:15:00Z"))
    for adjustment in ("raw", "split"):
        responses[adjustment]["bars"] = {"QQQ": [{"t": "2026-12-01T05:00:00Z", "c": 642}]}
    third = command(monkeypatch, capsys, session=next_open)
    assert third["plan"]["shadow_cash"] == "1350.2494" and set(third["plan"]["holdings"]) == {"QQQ"}
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT COUNT(*) FROM stocker_sim.fills").fetchone() == (1,)


def test_two_sessions_carry_shadow_state_after_the_saved_no_trade_open(capture, monkeypatch, capsys):
    dsn, path, prior, responses, opener = capture
    run(dsn, "init-db")
    prior.update(cash="902.125", peak_nav="1500")
    prior["positions"]["SPY"].update(shares="0.500000001", sessions_held=118, review_completed=True)
    path.write_text(json.dumps(prior))
    closing_bars(responses, SESSION, spy=706.123456789, qqq=638.125)
    first = command(monkeypatch, capsys, path)
    assert first["plan"]["target_session"] == TARGET and first["plan"]["exits"] == {}
    assert first["plan"]["shadow_nav"] == "1574.249229100623456789"
    path.unlink()

    next_open = "2026-12-01"
    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-11-30T21:15:00Z"))
    closing_bars(responses, TARGET, spy=699.4, qqq=641)
    assert command(monkeypatch, capsys, session=TARGET, exit_code=1)["reason"] == "OPENING_RESULT_MISSING"
    reseed = path.with_name("unrelated-state.json")
    reseed.write_text(json.dumps({**prior, "session": SESSION, "cash": "999"}))
    assert command(monkeypatch, capsys, reseed, session=TARGET, exit_code=1)["reason"] == "ALPACA_BOOTSTRAP_ALREADY_PLANNED"
    assert opener.open.call_count == 4
    assert [target for target, _, _ in published(dsn)] == [TARGET]

    no_trade = {"status": "no_trade", "target_session": TARGET}
    with psycopg.connect(dsn) as connection:
        execution.record_preflight(connection, date.fromisoformat(TARGET), None, no_trade)
    assert command(monkeypatch, capsys, session=TARGET, exit_code=1)["reason"] == "OPENING_RESULT_MISSING"
    assert opener.open.call_count == 4
    assert json.loads(run(dsn, "simulate-open", TARGET).stdout) == no_trade

    second = command(monkeypatch, capsys, session=TARGET)
    assert second["plan"]["target_session"] == next_open and second["plan"]["exits"] == {}
    assert second["plan"]["holdings"]["SPY"]["sessions_held"] == 120
    rows = {target: (frozen, result) for target, frozen, result in published(dsn)}
    assert rows[TARGET][1] == first and rows[next_open][1] == second
    frozen, _ = rows[next_open]
    assert frozen["prior_plan_id"] == first["request_id"]
    assert frozen["prior"] == {
        "session": SESSION, "cash": "902.125", "receivables": "0", "peak_nav": "1574.249229100623456789",
        "controller_mode": "full-risk-no-episode", "pending_intents": [],
        "positions": {
            "SPY": {"shares": "0.500000001", "peak_signal_close": "706.123456789", "sessions_held": 119,
                    "review_completed": True},
            "QQQ": {"shares": "0.5", "peak_signal_close": "640", "sessions_held": 6, "review_completed": False},
        },
    }
    assert json.loads(run(dsn, "simulate-open", next_open).stdout) == {"status": "no_trade", "target_session": next_open}
    assert opener.open.call_count == 8

    opener.open.side_effect = AssertionError("Carry-forward rerun requested Alpaca data")
    monkeypatch.setattr(postgres, "plan_close", Mock(side_effect=AssertionError("Carry-forward rerun recalculated")))
    monkeypatch.setenv("STOCKER_PLANNING_DSN", make_conninfo(dsn, options="-c default_transaction_read_only=on"))
    assert command(monkeypatch, capsys, session=TARGET) == second
    assert opener.open.call_count == 8
    assert len(published(dsn)) == 2


def test_unresolved_order_blocks_carry_forward_even_with_the_correct_no_trade_receipt(capture, monkeypatch, capsys):
    dsn, path, prior, _, opener = capture
    run(dsn, "init-db")
    command(monkeypatch, capsys, path)
    assert json.loads(run(dsn, "simulate-open", TARGET).stdout)["status"] == "no_trade"

    # Simulate a late restart of an older order from the offline journal.
    earlier = Path(__file__).with_name("fixtures") / "held-session.json"
    planned = json.loads(run(dsn, "plan-close", str(earlier)).stdout)["plan"]
    assert planned["target_session"] == SESSION and planned["exits"] == {"ALPHA": "4.5"}
    crash_morning(dsn, date.fromisoformat(SESSION), "sell_full_position", commit_outcome=False)
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT result->>'status' FROM stocker_rebuild.open_intents").fetchall() == [("unknown",)]
    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-11-30T21:15:00Z"))
    opener.open.side_effect = AssertionError("An unresolved order should block acquisition")
    assert command(monkeypatch, capsys, session=TARGET, exit_code=1)["reason"] == "OPENING_NO_TRADE_REQUIRED"
    path.write_text(json.dumps({**prior, "session": SESSION}))
    assert command(monkeypatch, capsys, path, session=TARGET, exit_code=1)["reason"] == "ALPACA_BOOTSTRAP_ALREADY_PLANNED"
    assert opener.open.call_count == 4
    assert {target for target, _, _ in published(dsn)} == {SESSION, TARGET}


def test_paper_journal_blocks_simulator_before_account_binding(capture, monkeypatch, capsys):
    dsn, path, _, _, market = capture
    monkeypatch.setenv("STOCKER_PAPER_DSN", dsn)
    monkeypatch.setenv("STOCKER_PAPER_COORDINATOR_DSN", dsn)
    assert command(monkeypatch, capsys, path, paper=True, exit_code=1)["reason"] == "PAPER_JOURNAL_NOT_INITIALIZED"
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "init-paper-db"])
    assert main() == 0
    assert command(monkeypatch, capsys, path, exit_code=1)["reason"] == "JOURNAL_BOUND_TO_PAPER"
    market.open.assert_not_called()

    first = command(monkeypatch, capsys, path, paper=True)
    assert first["plan"]["target_session"] == TARGET and first["plan"]["exits"] == {}
    simulator = json.loads(run(dsn, "simulate-open", TARGET, exit_code=1).stdout)
    assert simulator["reason"] == "JOURNAL_BOUND_TO_PAPER"
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT * FROM stocker_rebuild.paper_account").fetchall() == []
        assert connection.execute("SELECT * FROM stocker_rebuild.open_preflight").fetchall() == []

    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-11-30T21:15:00Z"))
    assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == "OPENING_RESULT_MISSING"
    # A pre-existing simulator receipt still cannot be used after initializing PAPER mode.
    monkeypatch.setenv(PAPER_BINDINGS[2], "c1d88e19-b0a9-4f6e-9836-1643b6f2d21b")
    with psycopg.connect(dsn) as connection:
        execution.record_preflight(connection, date.fromisoformat(TARGET), first["request_id"],
                                   {"status": "no_trade", "target_session": TARGET})
    assert command(monkeypatch, capsys, session=TARGET, exit_code=1)["reason"] == "JOURNAL_BOUND_TO_PAPER"
    assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == "PAPER_JOURNAL_ACCOUNT_MISMATCH"
    assert market.open.call_count == 4
    assert [target for target, _, _ in published(dsn)] == [TARGET]


@pytest.fixture
def paper_capture(capture, disposable_databases, monkeypatch):
    dsn = capture[0]
    coordinator = disposable_databases()
    account = "c1d88e19-b0a9-4f6e-9836-1643b6f2d21b"
    monkeypatch.setenv(PAPER_BINDINGS[2], account)
    monkeypatch.setenv("STOCKER_PAPER_DSN", dsn)
    monkeypatch.setenv("STOCKER_PAPER_COORDINATOR_DSN", coordinator)
    with monkeypatch.context() as env:
        for database in (coordinator, dsn):
            env.setenv("STOCKER_PAPER_DSN", database)
            env.setattr(sys, "argv", ["stocker_batch", "init-paper-db"])
            assert main() == 0
    return (*capture, coordinator, account)


def test_paper_carry_forward_requires_the_exact_approved_receipt(paper_capture, monkeypatch, capsys):
    dsn, path, _, responses, market, _, account = paper_capture
    other_account = "c92d4912-3929-4bba-8124-be994ccfc082"

    provider = Mock()
    provider.open.side_effect = [BytesIO(json.dumps({"id": account, "currency": "USD", "cash": "456"}).encode())]
    monkeypatch.setattr(alpaca_paper, "build_opener", lambda _: provider)
    with monkeypatch.context() as env:
        env.delenv("STOCKER_PLANNING_DSN")
        first = command(env, capsys, path, paper=True)
    assert first["plan"]["exits"] == {} and first["plan"]["target_session"] == TARGET
    plan_id = first["request_id"]
    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-11-30T21:15:00Z"))
    closing_bars(responses, TARGET, spy=704.5, qqq=639)
    assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == "OPENING_RESULT_MISSING"

    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-approve", TARGET, plan_id])
    assert main() == 0
    approval_id = json.loads(capsys.readouterr().out)["plan_approval_id"]
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", TARGET, approval_id])
    assert main() == 0
    opened = json.loads(capsys.readouterr().out)
    assert opened["status"] == "no_trade"
    assert main() == 0
    assert json.loads(capsys.readouterr().out) == opened
    provider.open.assert_called_once()
    request = provider.open.call_args.args[0]
    assert (request.get_method(), request.full_url) == ("GET", "https://paper-api.alpaca.markets/v2/account")
    assert command(monkeypatch, capsys, session=TARGET, exit_code=1)["reason"] == "JOURNAL_BOUND_TO_PAPER"

    with monkeypatch.context() as env:
        env.setenv(PAPER_BINDINGS[2], other_account)
        blocked = command(env, capsys, session=TARGET, paper=True, exit_code=1)
        assert blocked["reason"] == "PAPER_JOURNAL_ACCOUNT_MISMATCH"

    with psycopg.connect(dsn, autocommit=True) as connection:
        receipt, = connection.execute("SELECT result FROM stocker_rebuild.open_preflight").fetchone()
        assert receipt == {**opened, "paper_account_id": account}
        overwrite = "UPDATE stocker_rebuild.open_preflight SET result = %s WHERE plan_request_id = %s"
        for evidence, reason in (
            ({**receipt, "paper_account_id": other_account}, "PAPER_OPEN_RECEIPT_MISMATCH"),
            ({**receipt, "plan_approval_id": f"{plan_id}.{'0' * 64}"}, "PAPER_PLAN_APPROVAL_MISMATCH"),
        ):
            connection.execute(overwrite, (Jsonb(evidence), plan_id))
            assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == reason
        connection.execute(overwrite, (Jsonb(receipt), plan_id))

        change_plan = "UPDATE stocker_rebuild.close_runs SET result = %s WHERE request_id = %s"
        connection.execute(change_plan, (Jsonb({**first, "plan": {**first["plan"], "shadow_cash": "999"}}), plan_id))
        assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == "PAPER_PLAN_APPROVAL_MISMATCH"
        connection.execute(change_plan, (Jsonb(first), plan_id))

        snapshot, = connection.execute("SELECT frozen_input FROM stocker_rebuild.close_runs WHERE request_id = %s",
                                       (plan_id,)).fetchone()
        tamper = """
            UPDATE stocker_rebuild.close_runs
            SET frozen_input = jsonb_set(frozen_input, '{prior,positions,SPY,review_completed}', 'true')
            WHERE request_id = %s
        """
        connection.execute(tamper, (plan_id,))
        blocked = command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)
        assert blocked["reason"] == "PRIOR_CLOSE_FINGERPRINT_MISMATCH"
        connection.execute("UPDATE stocker_rebuild.close_runs SET frozen_input = %s WHERE request_id = %s",
                           (Jsonb(snapshot), plan_id))

    assert market.open.call_count == 4
    second = command(monkeypatch, capsys, session=TARGET, paper=True)
    assert second["plan"]["target_session"] == "2026-12-01"
    frozen = {target: snapshot for target, snapshot, _ in published(dsn)}["2026-12-01"]
    assert frozen["prior_plan_id"] == plan_id and frozen["prior"]["cash"] == "1000"
    assert frozen["prior"]["positions"]["SPY"]["sessions_held"] == 6

    market.open.side_effect = AssertionError("PAPER close rerun fetched market data")
    for name in PAPER_BINDINGS[:2]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("STOCKER_PAPER_DSN", make_conninfo(dsn, options="-c default_transaction_read_only=on"))
    assert command(monkeypatch, capsys, session=TARGET, paper=True) == second
    assert market.open.call_count == 8
    provider.open.assert_called_once()


@pytest.fixture
def interrupted_paper_exit(paper_capture, monkeypatch, capsys, request):
    _, path, prior, responses, market, _, account = paper_capture
    prior["positions"]["SPY"]["peak_signal_close"] = "1010"
    if getattr(request, "param", False):
        prior["positions"].pop("QQQ")
        prior["peak_nav"] = "1350"
        for adjustment in ("raw", "split"):
            responses[adjustment]["bars"].pop("QQQ")
    path.write_text(json.dumps(prior))
    first = command(monkeypatch, capsys, path, paper=True)
    assert first["plan"]["exits"] == {"SPY": "0.5"}

    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-11-30T21:15:00Z"))
    closing_bars(responses, TARGET, spy=699.4, qqq=641)
    if getattr(request, "param", False):
        for adjustment in ("raw", "split"):
            responses[adjustment]["bars"].pop("QQQ")
    responses["raw"]["bars"]["SPY"][0].update(o=701.2, v=1000)
    assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == "OPENING_EXIT_UNCONFIRMED"

    accepted = {}
    broker = Mock()
    account_response = {"id": account, "currency": "USD", "cash": "456", "trading_blocked": False,
                        "account_blocked": False}
    presubmit = {
        "/v2/account": account_response,
        "/v2/clock": {"timestamp": f"{TARGET}T09:31:00-05:00", "is_open": True, "next_close": f"{TARGET}T16:00:00-05:00"},
        "/v2/assets/SPY": {"symbol": "SPY", "class": "us_equity", "status": "active", "tradable": True,
                           "fractionable": True},
        "/v2/orders?status=open&limit=500": [],
        "/v2/positions": [{"symbol": "SPY", "qty": "0.5", "side": "long"}],
    }

    def respond(endpoint, *, order=None, allow_missing=False):
        if order is not None:
            assert (endpoint, order["symbol"], order["side"], order["qty"]) == ("/v2/orders", "SPY", "sell", "0.5")
            assert not accepted, "The PAPER sell was submitted twice"
            accepted.update(order, id="e4a2896d-d7c0-4102-94e6-48c5c11b84b0", status="filled",
                            filled_qty="0.5", filled_avg_price="680", filled_at=PAPER_FILLED_AT)
            raise SystemExit(74)
        if endpoint.startswith("/v2/orders:by_client_order_id?"):
            assert allow_missing
            if not accepted:
                return None
            assert endpoint == f"/v2/orders:by_client_order_id?client_order_id={accepted['client_order_id']}"
            return accepted
        if accepted and endpoint == "/v2/positions":
            return []
        return presubmit[endpoint]

    broker.side_effect = respond
    monkeypatch.setattr(alpaca_paper.PaperClient, "request", broker)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T14:31:00Z"))
    opening = ["stocker_batch", "paper-morning"]
    monkeypatch.setattr(sys, "argv", opening)
    with pytest.raises(SystemExit, match="74"):
        main()
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T21:15:00Z"))
    calls = broker.call_count
    assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == "OPENING_EXIT_UNCONFIRMED"
    assert broker.call_count == calls and market.open.call_count == 4
    return first, accepted, broker, opening


@pytest.fixture
def recovered_paper_exit(interrupted_paper_exit, monkeypatch, capsys):
    first, accepted, broker, opening = interrupted_paper_exit
    calls = broker.call_count
    monkeypatch.setattr(sys, "argv", opening)
    assert main() == 0
    settled = json.loads(capsys.readouterr().out)
    assert settled["status"] == "reconciled" and settled["remaining_shares"] == "0"
    assert settled["client_order_id"] == accepted["client_order_id"]
    assert settled["filled_at"] == PAPER_FILLED_AT
    assert sum(call.kwargs.get("order") is not None for call in broker.call_args_list) == 1
    assert broker.call_count == calls + 3
    return first, settled, broker


def test_paper_status_observes_the_original_order_across_recovery(paper_capture, interrupted_paper_exit, monkeypatch, capsys):
    dsn, _, _, _, market, _, _ = paper_capture
    plan, accepted, broker, opening = interrupted_paper_exit

    def observe(session):
        with monkeypatch.context() as read_only:
            for key in (*PAPER_BINDINGS, "STOCKER_PAPER_COORDINATOR_DSN"):
                read_only.delenv(key)
            read_only.setenv("STOCKER_PAPER_DSN", make_conninfo(dsn, options="-c default_transaction_read_only=on"))
            read_only.setattr(sys, "argv", ["stocker_batch", "paper-status", session])
            assert main() == 0
            return json.loads(capsys.readouterr().out)

    broker_calls, quote_calls = broker.call_count, market.open.call_count
    missing = observe("2026-12-01")
    assert missing["status"] == "observed" and missing["plan"] is None and missing["orders"] == []
    pending = observe(TARGET)
    assert pending["account_bound"] and pending["opening"] is None
    assert pending["plan"]["request_id"] == plan["request_id"] and pending["plan"]["exits"] == {"SPY": "0.5"}
    assert pending["orders"] == [{"client_order_id": accepted["client_order_id"], "symbol": "SPY", "kind": "paper_exit",
                                  "previous_order_id": None, "status": "unknown", "reason": "RECONCILIATION_REQUIRED"}]
    assert (broker.call_count, market.open.call_count) == (broker_calls, quote_calls)

    monkeypatch.setattr(sys, "argv", opening)
    assert main() == 0 and json.loads(capsys.readouterr().out)["status"] == "reconciled"
    after = observe(TARGET)
    assert after["orders"][0]["client_order_id"] == accepted["client_order_id"]
    assert after["orders"][0]["status"] == "reconciled" and market.open.call_count == quote_calls
    assert sum(call.kwargs.get("order") is not None for call in broker.call_args_list) == 1


def test_paper_status_does_not_initialize_a_missing_journal(disposable_database, monkeypatch, capsys):
    monkeypatch.setenv("STOCKER_PAPER_DSN", make_conninfo(disposable_database, options="-c default_transaction_read_only=on"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-status", TARGET])
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_JOURNAL_NOT_INITIALIZED"
    with psycopg.connect(disposable_database) as connection:
        assert connection.execute("SELECT to_regclass('stocker_rebuild.close_runs')").fetchone() == (None,)


def test_paper_status_reports_saved_no_trade_receipt(paper_capture, monkeypatch, capsys):
    _, path, _, _, market, _, account = paper_capture
    close = command(monkeypatch, capsys, path, paper=True)
    broker = Mock(return_value={"id": account, "currency": "USD", "cash": "1000"})
    monkeypatch.setattr(alpaca_paper.PaperClient, "request", broker)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T14:31:00Z"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-morning"])
    assert main() == 0 and json.loads(capsys.readouterr().out)["status"] == "no_trade"
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-status", TARGET])
    assert main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["plan"]["request_id"] == close["request_id"]
    assert result["opening"] == {"status": "no_trade", "reason": None} and result["orders"] == []
    assert broker.call_count == 1 and market.open.call_count == 4


@pytest.mark.parametrize(("change", "reason"), [
    pytest.param({"status": "rejected", "filled_at": None}, "PAPER_ORDER_EVIDENCE_MISMATCH", id="rejected-full-size"),
    pytest.param({"filled_at": "2026-12-01T14:31:30Z"}, "PAPER_FILL_SESSION_MISMATCH", id="next-trading-day"),
    pytest.param({"filled_at": None}, "PAPER_FILL_SESSION_MISMATCH", id="missing-fill-time"),
    pytest.param({"filled_at": f"{TARGET}T09:31:30"}, "PAPER_FILL_SESSION_MISMATCH", id="timezone-missing"),
])
def test_paper_close_blocks_unverified_full_fill(paper_capture, interrupted_paper_exit, monkeypatch, capsys, change, reason):
    dsn, _, _, _, market, _, _ = paper_capture
    _, accepted, broker, opening = interrupted_paper_exit
    accepted.update(change)
    calls = broker.call_count
    monkeypatch.setattr(sys, "argv", opening)
    assert main() == EX_TEMPFAIL
    refused = json.loads(capsys.readouterr().out)
    assert (refused["status"], refused["reason"], refused["client_order_id"]) == (
        "unknown", reason, accepted["client_order_id"],
    )
    assert broker.call_count == calls + 2  # Verify the account and look up the original order.
    assert sum(call.kwargs.get("order") is not None for call in broker.call_args_list) == 1
    assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == "OPENING_EXIT_UNCONFIRMED"
    assert market.open.call_count == 4
    assert [target for target, _, _ in published(dsn)] == [TARGET]


def test_scheduled_evening_retries_then_recovers_the_original_sell(paper_capture, interrupted_paper_exit, monkeypatch, capsys):
    dsn, _, _, _, market, _, _ = paper_capture
    _, accepted, broker, _ = interrupted_paper_exit
    filled = dict(accepted)
    accepted.update(status="accepted", filled_qty="0", filled_avg_price=None, filled_at=None)
    monkeypatch.setattr(paper_evening, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T21:16:00Z"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-evening"])
    assert main() == EX_TEMPFAIL
    outcome = json.loads(capsys.readouterr().out)
    assert (outcome["status"], outcome["client_order_id"]) == ("unknown", accepted["client_order_id"])
    assert market.open.call_count == 4
    assert [target for target, _, _ in published(dsn)] == [TARGET]

    accepted.update(filled)
    assert main() == 0
    planned = json.loads(capsys.readouterr().out)
    assert planned["plan"]["shadow_cash"] == "1350.2494"
    assert sum(call.kwargs.get("order") is not None for call in broker.call_args_list) == 1

    calls = broker.call_count
    assert main() == 0
    assert json.loads(capsys.readouterr().out) == planned
    assert broker.call_count == calls and market.open.call_count == 8


def test_scheduled_morning_reconciles_an_earlier_sell_under_its_original_id(paper_capture, interrupted_paper_exit, monkeypatch, capsys):
    dsn, _, _, _, market, _, _ = paper_capture
    _, accepted, broker, opening = interrupted_paper_exit
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat("2026-12-01T14:31:00Z"))
    monkeypatch.setattr(sys, "argv", opening)
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "NO_SAVED_PLAN"
    assert market.open.call_count == 4
    assert sum(call.kwargs.get("order") is not None for call in broker.call_args_list) == 1
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT client_order_id, result->>'status' FROM stocker_rebuild.open_intents").fetchall() == [
            (accepted["client_order_id"], "reconciled"),
        ]


@pytest.mark.parametrize("interrupted_paper_exit", [False, True], indirect=True, ids=["with-holding", "cash-only"])
def test_paper_close_carries_a_recovered_full_sell_once(paper_capture, recovered_paper_exit, monkeypatch, capsys):
    dsn, _, starting, responses, market, _, _ = paper_capture
    first, settled, broker = recovered_paper_exit
    calls = broker.call_count
    second = command(monkeypatch, capsys, session=TARGET, paper=True)
    next_open = "2026-12-01"
    assert second["plan"]["target_session"] == next_open and second["plan"]["exits"] == {}
    empty = "QQQ" not in starting["positions"]
    assert second["plan"]["shadow_cash"] == "1350.2494"
    assert second["plan"]["shadow_nav"] == ("1350.2494" if empty else "1670.7494")
    assert set(second["plan"]["holdings"]) == (set() if empty else {"QQQ"})
    frozen = {target: snapshot for target, snapshot, _ in published(dsn)}[next_open]
    assert frozen["prior_plan_id"] == first["request_id"] and frozen["opening_exit"] == {"security_id": "SPY", "raw_open": "701.2"}
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT result FROM stocker_rebuild.open_intents").fetchall() == [(settled,)]

    with monkeypatch.context() as guard:
        guard.setattr(postgres, "plan_close", Mock(side_effect=AssertionError("PAPER close rerun replanned")))
        guard.setenv("STOCKER_PAPER_DSN", make_conninfo(dsn, options="-c default_transaction_read_only=on"))
        assert command(guard, capsys, session=TARGET, paper=True) == second
    assert broker.call_count == calls and market.open.call_count == 8

    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{next_open}T14:31:00Z"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-morning"])
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "no_trade"
    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-12-01T21:15:00Z"))
    for adjustment in ("raw", "split"):
        responses[adjustment]["bars"] = {"QQQ": [{"t": "2026-12-01T05:00:00Z", "c": 642}]}
    following = command(monkeypatch, capsys, session=next_open, paper=True)["plan"]
    assert following["shadow_cash"] == "1350.2494"
    assert following["holdings"].keys() == second["plan"]["holdings"].keys()
    assert broker.call_count == calls + 1 and market.open.call_count == (8 if empty else 12)


def test_ranked_close_uses_reconciled_sale_proceeds_and_excludes_the_sold_symbol(
    paper_capture, interrupted_paper_exit, monkeypatch, capsys,
):
    dsn, path, _, responses, market, _, _ = paper_capture
    _, accepted, broker, morning = interrupted_paper_exit
    frame = next_ranking(json.loads((Path(__file__).with_name("fixtures") / "v5-ranking.json").read_bytes()))
    frame["held_issuers"] = {"QQQ": "ISSUER-A"}
    frame["securities"]["H"].update(ticker="QQQ", raw_close="641")
    frame["securities"]["A"].update(ticker="SPY", raw_close="699.4", issuer_id="ISSUER-SOLD")
    frame["securities"]["C"].update(ticker="DIA", raw_close="20", issuer_id="ISSUER-SOLD")
    ranking = path.with_name("post-sale-ranking.json")
    ranking.write_text(json.dumps(frame))
    with monkeypatch.context() as guard:
        guard.setattr(alpaca_close, "select_candidate", Mock(side_effect=AssertionError("an unresolved sell ran ranking")))
        assert command(guard, capsys, session=TARGET, paper=True, ranking=ranking,
                       exit_code=1)["reason"] == "OPENING_EXIT_UNCONFIRMED"
    assert market.open.call_count == 4
    assert [target for target, _, _ in published(dsn)] == [TARGET]

    monkeypatch.setattr(sys, "argv", morning)
    assert main() == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["client_order_id"] == accepted["client_order_id"] and receipt["status"] == "reconciled"
    scope_market_bars(market)
    for adjustment in ("raw", "split"):
        responses[adjustment]["bars"]["DIA"] = [{"t": f"{TARGET}T05:00:00Z", "c": 20}]

    opening = Mock(wraps=alpaca_close.apply_opening)
    monkeypatch.setattr(alpaca_close, "apply_opening", opening)
    monkeypatch.setattr(planning, "apply_opening", Mock(side_effect=AssertionError("ranked close reapplied the sale")))
    calls = broker.call_count
    result = command(monkeypatch, capsys, session=TARGET, paper=True, ranking=ranking)
    assert result["plan"]["buys"] == {"DIA": "83.53"} and result["plan"]["exits"] == {}
    assert result["plan"]["shadow_cash"] == "1350.2494" and result["plan"]["shadow_nav"] == "1670.7494"
    assert result["plan"]["holdings"].keys() == {"QQQ"}
    assert price_requests(market, 4) == [("raw", "SPY"), ("raw", "DIA,QQQ"), ("split", "DIA,QQQ,SPY")]
    assert market.open.call_count == 9 and broker.call_count == calls

    with monkeypatch.context() as guard:
        guard.setattr(alpaca_close, "select_candidate", Mock(side_effect=AssertionError("published close ranked again")))
        assert command(guard, capsys, session=TARGET, paper=True, ranking=ranking) == result
    assert opening.call_count == 1 and market.open.call_count == 9
    assert sum(call.kwargs.get("order") is not None for call in broker.call_args_list) == 1


def test_cash_only_paper_seed_without_admission_needs_no_market_quotes(paper_capture, monkeypatch, capsys):
    dsn, path, prior, _, market, _, _ = paper_capture
    prior.update(cash="125000", peak_nav="125000", positions={})
    path.write_text(json.dumps(prior))
    result = command(monkeypatch, capsys, path, paper=True)
    assert result["plan"]["shadow_nav"] == "125000"
    assert result["plan"]["holdings"] == {} and result["plan"]["exits"] == {}
    with monkeypatch.context() as guard:
        guard.setenv("STOCKER_PAPER_DSN", make_conninfo(dsn, options="-c default_transaction_read_only=on"))
        assert command(guard, capsys, path, paper=True) == result
    market.open.assert_not_called()


@pytest.fixture
def first_package(paper_capture, monkeypatch):
    _, input_path, prior, _, _, _, account = paper_capture
    prior.update(cash="125000", peak_nav="125000", positions={})
    dates = planning.closing_calendar(date.fromisoformat(SESSION)).sessions_window(SESSION, -5).strftime("%Y-%m-%d")
    bundle = {"schema": "stocker.paper-bootstrap/1", "prior": prior, "window": {
        "schema": "stocker.paper-price-window/1", "session": SESSION, "securities": {},
        "seed": {"formation_started": False, "orders": [{"session": day, "order": []} for day in dates[:-1]]},
    }}
    path = input_path.with_name("bootstrap.json")
    directory = input_path.with_name("prices")
    path.write_text(json.dumps(bundle))
    responses = {
        "/v2/account": {"id": account, "currency": "USD", "cash": "125000",
                        "trading_blocked": False, "account_blocked": False},
        "/v2/positions": [],
        "/v2/orders?status=open&limit=500": [],
    }

    def read_only(endpoint, *, order=None, allow_missing=False):
        assert order is None
        return responses[endpoint]

    broker = Mock(side_effect=read_only)
    monkeypatch.setattr(alpaca_paper.PaperClient, "request", broker)
    monkeypatch.setattr(paper_bootstrap_start, "utcnow", lambda: datetime.fromisoformat("2026-11-27T18:15:00Z"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "bootstrap-paper", str(path), str(directory)])
    return paper_capture, path, directory, bundle, responses, broker


@pytest.mark.parametrize("existing", [False, True], ids=["install", "reuse-matching-window"])
def test_bootstrap_binds_and_replays_the_first_close_once(first_package, monkeypatch, capsys, existing):
    (dsn, _, _, _, market, _, account), path, directory, bundle, _, broker = first_package
    window = directory / f"{SESSION}.json"
    initial = None
    if existing:
        directory.mkdir()
        retained = {key: value for key, value in bundle["window"].items() if key != "seed"}
        initial = json.dumps(retained)
        window.write_text(initial)
    assert main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["plan"]["shadow_cash"] == "125000" and result["plan"]["holdings"] == {}
    assert broker.call_count == 3 and market.open.call_count == 0
    if initial is not None:
        assert window.read_text() == initial
    else:
        assert json.loads(window.read_text()) == bundle["window"]
    with psycopg.connect(dsn) as connection:
        assert str(connection.execute("SELECT account_id FROM stocker_rebuild.paper_account").fetchone()[0]) == account
    assert published(dsn)[0][1]["bootstrap"]["account_id"] == account

    with monkeypatch.context() as guard:
        guard.setattr(paper_bootstrap_start, "bootstrap_ranking", Mock(side_effect=AssertionError("recompiled the first close")))
        assert main() == 0
        assert json.loads(capsys.readouterr().out) == result
    assert broker.call_count == 3 and market.open.call_count == 0

    bundle["prior"]["cash"] = "120000"
    path.write_text(json.dumps(bundle))
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_BOOTSTRAP_JOURNAL_IN_USE"
    assert broker.call_count == 3

    monkeypatch.setenv(PAPER_BINDINGS[2], "c92d4916-430d-48f1-aba6-a80e4985119b")
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T14:31:00Z"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-morning"])
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_JOURNAL_ACCOUNT_MISMATCH"
    assert broker.call_count == 3


@pytest.mark.parametrize(("change", "reason"), [
    ("insufficient-cash", "PAPER_BOOTSTRAP_CASH_MISMATCH"),
    ("book-mismatch", "PAPER_BOOTSTRAP_BOOK_MISMATCH"),
    ("order-pending", "PAPER_OPEN_ORDERS_EXIST"),
    ("late", "PAPER_BOOTSTRAP_TARGET_OPENED"),
    ("window-conflict", "PAPER_BOOTSTRAP_WINDOW_CONFLICT"),
])
def test_bootstrap_blocks_before_publishing_an_inconsistent_first_plan(first_package, monkeypatch, capsys, change, reason):
    (dsn, _, _, _, market, _, _), _, directory, bundle, responses, broker = first_package
    window = directory / f"{SESSION}.json"
    original = None
    if change == "insufficient-cash":
        responses["/v2/account"]["cash"] = "124999"
    elif change == "book-mismatch":
        responses["/v2/positions"] = [{"symbol": "SPY", "qty": "0.1", "side": "long"}]
    elif change == "order-pending":
        responses["/v2/orders?status=open&limit=500"] = [{
            "id": "ea6c93df-d8f5-48f6-8388-b28b563ced18", "client_order_id": "existing", "symbol": "SPY",
            "side": "buy", "status": "accepted",
        }]
    elif change == "late":
        monkeypatch.setattr(paper_bootstrap_start, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T14:30:00Z"))
    else:
        directory.mkdir()
        resident = deepcopy(bundle["window"])
        resident["seed"]["formation_started"] = True
        original = json.dumps(resident)
        window.write_text(original)
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == reason
    assert published(dsn) == []
    assert (window.read_text() if window.exists() else None) == original
    market.open.assert_not_called()
    if change == "late":
        broker.assert_not_called()


def test_bootstrap_check_is_read_only_and_launch_checks_the_account_again(first_package, monkeypatch, capsys):
    (dsn, _, _, _, market, _, _), path, directory, _, responses, broker = first_package
    command = ["stocker_batch", "bootstrap-paper", str(path), str(directory)]
    with monkeypatch.context() as check:
        check.setenv("STOCKER_PAPER_DSN", make_conninfo(dsn, options="-c default_transaction_read_only=on"))
        check.setattr(sys, "argv", [*command, "--check"])
        assert main() == 0
        ready = json.loads(capsys.readouterr().out)
    assert ready["status"] == "ready" and ready["target_session"] == TARGET and not ready["window_installed"]
    assert not directory.exists() and published(dsn) == []
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT count(*) FROM stocker_rebuild.paper_account").fetchone() == (0,)
    assert broker.call_count == 3

    responses["/v2/account"]["cash"] = "0"
    monkeypatch.setattr(sys, "argv", command)
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_BOOTSTRAP_CASH_MISMATCH"
    assert broker.call_count == 4 and not directory.exists() and published(dsn) == []
    market.open.assert_not_called()


def test_bootstrap_blocks_if_the_target_opens_during_preflight(first_package, monkeypatch, capsys):
    (dsn, _, _, _, market, _, _), _, _, _, _, broker = first_package
    advanced = iter((datetime.fromisoformat("2026-11-27T18:15:00Z"),
                     datetime.fromisoformat(f"{TARGET}T14:30:00Z")))
    monkeypatch.setattr(alpaca_close, "utcnow", lambda: next(advanced))
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_BOOTSTRAP_TARGET_OPENED"
    assert published(dsn) == []
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT count(*) FROM stocker_rebuild.paper_account").fetchone() == (0,)
    assert broker.call_count == 3
    market.open.assert_not_called()


def test_prepared_empty_paper_book_buys_then_exits_its_actual_paper_position(paper_capture, monkeypatch, capsys):
    dsn, input_path, _, quotes, market, _, account = paper_capture
    retained = input_path.with_name("retained-prices")
    retained.mkdir()
    directory = input_path.with_name("published-prices")
    package = input_path.with_name("first-close.json")
    dates = planning.closing_calendar(date.fromisoformat(SESSION)).sessions_window(SESSION, -131)
    days = list(dates.strftime("%Y-%m-%d"))
    bars = [{"session": day, "raw_close": str(100 + i // 3 + i % 2),
             "signal_close": 100 + i // 3 + i % 2, "volume": 1_000_000} for i, day in enumerate(days)]
    for index in range(126, len(days)):
        session = days[index]
        (retained / f"{session}.json").write_text(json.dumps({
            "schema": "stocker.paper-price-window/1", "session": session,
            "securities": {"D": {"ticker": "DIA", "issuer_id": "ISSUER-D", "category": "Domestic Common Stock",
                                 "first_session": days[0], "bars": bars[index-126:index+1]}},
        }))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "prepare-paper-bootstrap", SESSION, str(retained),
                                     "--cash-usd", "125000", "--formation-started"])
    assert main() == 0
    package.write_text(capsys.readouterr().out)

    sell_day = "2026-12-02"
    filled, sold = {}, {}
    responses = {
        "/v2/account": {"id": account, "currency": "USD", "cash": "125000", "trading_blocked": False, "account_blocked": False},
        "/v2/positions": [],
        "/v2/orders?status=open&limit=500": [],
        "/v2/assets/DIA": {"symbol": "DIA", "class": "us_equity", "status": "active", "tradable": True, "fractionable": True},
        "/v2/clock": {"timestamp": f"{TARGET}T09:31:00-05:00", "is_open": True, "next_close": f"{TARGET}T16:00:00-05:00"},
    }

    def respond(endpoint, *, order=None, allow_missing=False):
        if order is not None:
            if order["side"] == "sell":
                assert not sold, "The recovered sell was submitted twice"
                assert (endpoint, order["symbol"], order["qty"]) == ("/v2/orders", "DIA", "125")
                sold.update(order, id="c1d993af-f7b8-4bd5-a74a-329a0420ea92", status="accepted", filled_qty="0")
                raise SystemExit(74)
            assert not filled, "The first scheduled buy was submitted twice"
            assert (endpoint, order["symbol"], order["side"], order["notional"]) == ("/v2/orders", "DIA", "buy", "6250")
            filled.update(order, id="ea6c93df-d8f5-48f6-8388-b28b563ced18", status="filled",
                          filled_qty="125", filled_avg_price="50", filled_at=PAPER_FILLED_AT)
            responses["/v2/positions"] = [{"symbol": "DIA", "qty": "125", "side": "long"}]
            return filled
        if endpoint.startswith("/v2/orders:by_client_order_id?"):
            assert allow_missing
            return next((trade for trade in (filled, sold) if trade and endpoint.endswith(trade["client_order_id"])), None)
        return responses[endpoint]

    broker = Mock(side_effect=respond)
    monkeypatch.setattr(alpaca_paper.PaperClient, "request", broker)
    monkeypatch.setattr(paper_bootstrap_start, "utcnow", lambda: datetime.fromisoformat("2026-11-27T18:15:00Z"))
    command = ["stocker_batch", "bootstrap-paper", str(package), str(directory)]
    monkeypatch.setattr(sys, "argv", [*command, "--check"])
    assert main() == 0 and json.loads(capsys.readouterr().out)["status"] == "ready"
    assert market.open.call_count == 0 and published(dsn) == []

    monkeypatch.setattr(sys, "argv", command)
    for adjustment in ("raw", "split"):
        quotes[adjustment]["bars"] = {"DIA": [{"t": BAR_TIME, "c": bars[-1]["signal_close"], "v": 1000000}]}
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["plan"]["buys"] == {"DIA": "6250"}
    assert price_requests(market, 0) == [("raw", "DIA"), ("split", "DIA")]

    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T14:31:00Z"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-morning"])
    assert main() == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["client_order_id"] == filled["client_order_id"] and receipt["status"] == "reconciled"
    assert main() == 0 and json.loads(capsys.readouterr().out) == receipt

    for adjustment in ("raw", "split"):
        quotes[adjustment]["bars"] = {"DIA": [{"t": f"{TARGET}T05:00:00Z", "c": 50, "o": 50, "v": 1000000}]}
    evening = datetime.fromisoformat(f"{TARGET}T21:16:00Z")
    monkeypatch.setattr(alpaca_close, "utcnow", lambda: evening)
    monkeypatch.setattr(paper_evening, "utcnow", lambda: evening)
    monkeypatch.setenv("STOCKER_PAPER_RANKING_DIR", str(directory))
    monkeypatch.setenv("STOCKER_PAPER_REFRESH_WINDOWS", "1")
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-evening"])
    assert main() == 0
    close = json.loads(capsys.readouterr().out)
    assert close["plan"]["holdings"]["DIA"] == {"shares": "124", "sessions_held": 0, "peak_signal_close": "50"}
    assert close["plan"]["shadow_cash"] == "118793.8" and close["plan"].get("buys", {}) == {}
    assert price_requests(market, 4) == [("raw", "DIA"), ("split", "DIA")]
    assert market.open.call_count == 8 and (directory / f"{TARGET}.json").exists()
    assert sum(call.kwargs.get("order") is not None for call in broker.call_args_list) == 1
    assert main() == 0 and json.loads(capsys.readouterr().out) == close
    assert market.open.call_count == 8

    stop_day = "2026-12-01"
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{stop_day}T14:31:00Z"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-morning"])
    assert main() == 0 and json.loads(capsys.readouterr().out)["status"] == "no_trade"

    def evening_close(day):
        for adjustment in ("raw", "split"):
            quotes[adjustment]["bars"] = {"DIA": [{"t": f"{day}T05:00:00Z", "c": 34, "o": 34, "v": 1000000}]}
        instant = datetime.fromisoformat(f"{day}T21:16:00Z")
        monkeypatch.setattr(alpaca_close, "utcnow", lambda: instant)
        monkeypatch.setattr(paper_evening, "utcnow", lambda: instant)
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-evening"])

    evening_close(stop_day)
    assert main() == 0
    stopped = json.loads(capsys.readouterr().out)
    assert stopped["plan"]["exits"] == {"DIA": "124"}
    frozen = next(row[1] for row in published(dsn) if row[0] == sell_day)
    assert frozen["paper_share_balances"] == {"DIA": "125"}

    responses["/v2/clock"] = {"timestamp": f"{sell_day}T09:31:00-05:00", "is_open": True,
                              "next_close": f"{sell_day}T16:00:00-05:00"}
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{sell_day}T14:31:00Z"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-morning"])
    with psycopg.connect(dsn, autocommit=True) as connection:
        query = f"UPDATE {postgres.TABLE} SET frozen_input = %s WHERE request_id = %s"
        changed = {**frozen, "paper_share_balances": {"DIA": "124"}}
        connection.execute(query, (Jsonb(changed), stopped["request_id"]))
        previous_calls = broker.call_count
        assert main() == 1 and json.loads(capsys.readouterr().out)["reason"] == "PAPER_MORNING_CAPTURE_INVALID"
        assert broker.call_count == previous_calls
        connection.execute(query, (Jsonb(frozen), stopped["request_id"]))
    responses["/v2/positions"][0]["qty"] = "126"
    assert main() == 1 and json.loads(capsys.readouterr().out)["reason"] == "PAPER_POSITION_DIFFERS_FROM_PLAN"
    assert not sold
    responses["/v2/positions"][0]["qty"] = "125"
    with pytest.raises(SystemExit, match="74"):
        main()

    evening_close(sell_day)
    stock_calls = market.open.call_count
    assert main() == EX_TEMPFAIL
    assert json.loads(capsys.readouterr().out)["client_order_id"] == sold["client_order_id"]
    assert market.open.call_count == stock_calls and not (directory / f"{sell_day}.json").exists()

    sold.update(status="filled", filled_qty="125", filled_avg_price="34", filled_at=f"{sell_day}T14:32:00Z")
    responses["/v2/positions"] = []
    assert main() == 0
    final = json.loads(capsys.readouterr().out)
    assert final["plan"]["holdings"] == {} and final["plan"]["shadow_cash"] == "123005.584"
    assert main() == 0 and json.loads(capsys.readouterr().out) == final
    assert sum(call.kwargs.get("order") is not None for call in broker.call_args_list) == 2
    assert "paper_share_balances" not in published(dsn)[-1][1]


@pytest.mark.parametrize("next_candidate", ["DIA", "SPY"], ids=["distinct-ticker", "reused-ticker"])
def test_ranked_close_retains_sale_cooldown_across_a_no_trade_open(
    paper_capture, recovered_paper_exit, monkeypatch, capsys, next_candidate,
):
    dsn, path, _, responses, market, _, _ = paper_capture
    _, _, broker = recovered_paper_exit
    frame = next_ranking(json.loads((Path(__file__).with_name("fixtures") / "v5-ranking.json").read_bytes()))
    frame["held_issuers"] = {"QQQ": "ISSUER-A"}
    frame["securities"]["H"].update(ticker="QQQ", raw_close="641")
    frame["securities"]["A"].update(ticker="SPY", raw_close="699.4", issuer_id="ISSUER-SOLD")
    for listing in frame["securities"].values():
        if "signals" in listing:
            listing["signals"]["recent"] = -0.1
    file = path.with_name("cooldown-ranking.json")
    file.write_text(json.dumps(frame))
    scope_market_bars(market)
    sold = command(monkeypatch, capsys, session=TARGET, paper=True, ranking=file)
    assert sold["plan"].get("buys", {}) == {}
    assert sold["plan"]["shadow_cash"] == "1350.2494"

    next_open = "2026-12-01"
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{next_open}T14:31:00Z"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-morning"])
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "no_trade"
    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat(f"{next_open}T21:15:00Z"))
    for adjustment in ("raw", "split"):
        responses[adjustment]["bars"] = {
            ticker: [{"t": f"{next_open}T05:00:00Z", "c": price}]
            for ticker, price in (("QQQ", 642), ("SPYX", 20), (next_candidate, 20))
        }
    frame["session"] = next_open
    frame["previous"] = [*frame["previous"][1:], {"session": TARGET, "order": list("ABCD")}]
    frame["securities"]["H"]["raw_close"] = "642"
    frame["securities"]["A"].update(ticker="SPYX", raw_close="20")
    frame["securities"]["A"]["signals"]["recent"] = 0.1
    frame["securities"]["C"].update(ticker=next_candidate, raw_close="20")
    frame["securities"]["C"]["signals"]["recent"] = 0.1
    file.write_text(json.dumps(frame))
    ranked = command(monkeypatch, capsys, session=next_open, paper=True, ranking=file)
    assert ranked["plan"]["buys"] == {next_candidate: "83.56"}
    payload = {target: frozen for target, frozen, _ in published(dsn)}["2026-12-02"]
    assert payload["rank_cooldown"] == {"tickers": ["SPY"], "security_ids": ["A"], "fallback_tickers": []}
    assert sum(call.kwargs.get("order") is not None for call in broker.call_args_list) == 1

    calendar = planning.closing_calendar(date.fromisoformat(TARGET))
    with psycopg.connect(dsn) as connection:
        last_cooling = calendar.session_offset(TARGET, 20).date()
        assert close_carry.rank_cooldown(connection, last_cooling, calendar, ()).security_ids == ("A",)
        eligible = calendar.session_offset(TARGET, 21).date()
        assert close_carry.rank_cooldown(connection, eligible, calendar, ()).tickers == ()


def test_scheduled_close_credits_a_sell_batch_with_a_verified_remainder_once(paper_capture, monkeypatch, capsys):
    dsn, path, prior, responses, market, _, account = paper_capture
    prior["positions"]["SPY"]["peak_signal_close"] = "1010"
    prior["positions"]["DIA"] = {**prior["positions"]["SPY"], "peak_signal_close": "120"}
    path.write_text(json.dumps(prior))
    for adjustment in ("raw", "split"):
        responses[adjustment]["bars"]["DIA"] = [{"t": BAR_TIME, "c": 80}]
    first = command(monkeypatch, capsys, path, paper=True)
    assert first["plan"]["exits"] == {"DIA": "0.5", "SPY": "0.5"}

    positions = {"DIA": "0.5", "SPY": "0.5"}
    orders = {}
    broker_ids = iter(("29404abb-562e-491a-8541-e669bbfa4b2f", "5644cc56-3096-4098-8d08-d877db2684cf",
                       "b44cc617-960e-4106-9033-7b00ffdf8207"))

    def broker(endpoint, *, order=None, allow_missing=False):
        if order is not None:
            client_id, symbol, shares = (order[key] for key in ("client_order_id", "symbol", "qty"))
            assert client_id not in orders and positions[symbol] == shares and order["side"] == "sell"
            if not orders:
                positions[symbol] = "0.3"
                fill = {"status": "canceled", "filled_qty": "0.2", "filled_at": None}
            else:
                del positions[symbol]
                fill = {"status": "filled", "filled_qty": shares, "filled_at": PAPER_FILLED_AT}
            orders[client_id] = {**order, **fill, "id": next(broker_ids), "filled_avg_price": "100"}
            return orders[client_id]
        if endpoint.startswith("/v2/orders:by_client_order_id?"):
            assert allow_missing
            return orders.get(endpoint.split("=")[-1])
        if endpoint.startswith("/v2/assets/"):
            return {"symbol": endpoint.rsplit("/", 1)[-1], "class": "us_equity", "status": "active",
                    "tradable": True, "fractionable": True}
        return {
            "/v2/account": {"id": account, "currency": "USD", "cash": "456", "trading_blocked": False, "account_blocked": False},
            "/v2/clock": {"timestamp": f"{TARGET}T09:31:00-05:00", "is_open": True, "next_close": f"{TARGET}T16:00:00-05:00"},
            "/v2/positions": [{"symbol": symbol, "qty": qty, "side": "long"} for symbol, qty in positions.items()],
            "/v2/orders?status=open&limit=500": [],
        }[endpoint]

    monkeypatch.setattr(alpaca_paper.PaperClient, "request", Mock(side_effect=broker))
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T14:31:00Z"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-morning"])
    assert main() == 1
    partial = json.loads(capsys.readouterr().out)
    assert partial["status"] == "partial" and partial["security_id"] == "DIA"

    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T21:16:00Z"))
    closing_bars(responses, TARGET, spy=699.4, qqq=641)
    for adjustment in ("raw", "split"):
        responses[adjustment]["bars"]["DIA"] = [{"t": f"{TARGET}T05:00:00Z", "c": 81}]
    responses["raw"]["bars"]["DIA"][0].update(o=80, v=1000)
    responses["raw"]["bars"]["SPY"][0].update(o=701.2, v=1000)
    assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == "OPENING_EXIT_UNCONFIRMED"
    assert market.open.call_count == 4

    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", TARGET, partial["plan_approval_id"],
                                      "--resume-after", partial["client_order_id"]])
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "reconciled"
    assert [(order["symbol"], order["qty"]) for order in orders.values()] == [("DIA", "0.5"), ("DIA", "0.3"), ("SPY", "0.5")]
    with psycopg.connect(dsn, autocommit=True) as connection:
        change = """
            UPDATE stocker_rebuild.open_intents SET result = jsonb_set(result, '{remaining_shares}', %s)
            WHERE client_order_id = %s
        """
        connection.execute(change, (Jsonb("0.2"), partial["client_order_id"]))
        assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == "OPENING_EXIT_UNCONFIRMED"
        assert market.open.call_count == 4
        connection.execute(change, (Jsonb("0.3"), partial["client_order_id"]))
    second = command(monkeypatch, capsys, session=TARGET, paper=True)
    assert second["plan"]["shadow_cash"] == "1390.2094"
    assert second["plan"]["shadow_nav"] == "1710.7094"
    assert second["plan"]["holdings"].keys() == {"QQQ"}
    frozen = {target: snapshot for target, snapshot, _ in published(dsn)}["2026-12-01"]
    assert frozen["opening_exits"] == {"DIA": "80", "SPY": "701.2"}

    monkeypatch.setattr(postgres, "plan_close", Mock(side_effect=AssertionError("Close rerun recalculated the sales")))
    assert command(monkeypatch, capsys, session=TARGET, paper=True) == second
    assert market.open.call_count == 8


@pytest.fixture
def admission_capture(paper_capture):
    _, path, prior, responses, _, _, _ = paper_capture
    prior.update(cash="99900", peak_nav="100000",
                 positions={"QQQ": {**prior["positions"]["QQQ"], "shares": "1", "peak_signal_close": "100"}})
    path.write_text(json.dumps(prior))
    for adjustment in ("raw", "split"):
        responses[adjustment]["bars"] = {symbol: [{"t": BAR_TIME, "c": 100}] for symbol in ("QQQ", "DIA")}

    frame = json.loads((Path(__file__).with_name("fixtures") / "v5-ranking.json").read_bytes())
    frame["held_issuers"] = {"QQQ": "ISSUER-A"}
    frame["securities"]["H"]["ticker"] = "QQQ"
    frame["securities"]["C"]["ticker"] = "DIA"
    ranking = path.with_name("ranking.json")
    ranking.write_text(json.dumps(frame))
    return paper_capture, ranking, frame


@pytest.mark.parametrize("ranked", [False, True], ids=["explicit", "ranked"])
def test_paper_buy_admission_reconciles_before_updating_the_shadow_book(admission_capture, monkeypatch, capsys, ranked):
    (dsn, path, _, responses, market, _, account), ranking, frame = admission_capture
    if ranked:
        frame["securities"]["A"]["signals"]["score"] = 1e20
        frame["securities"]["D"]["signals"]["recent"] = -0.0
        ranking.write_text(json.dumps(frame))
    selection = {"ranking": ranking} if ranked else {"admission": "DIA"}
    first = command(monkeypatch, capsys, path, paper=True, **selection)
    assert first["plan"]["buys"] == {"DIA": "5000"}
    assert first["plan"]["target_session"] == TARGET and first["plan"]["exits"] == {}
    assert first["plan"]["holdings"].keys() == {"QQQ"}
    with monkeypatch.context() as guard:
        guard.setattr(alpaca_close, "select_candidate", Mock(side_effect=AssertionError("published close ranked again")))
        assert command(guard, capsys, path, paper=True, **selection) == first
        assert command(guard, capsys, path, paper=True) == first
        if ranked:
            frozen = published(dsn)[0][1]
            assert frozen["admission_candidate"] == "DIA"
            assert json.loads(frozen["ranking"])["securities"]["A"]["ticker"] == "ALFA"
            frame["securities"]["A"]["signals"]["score"] = 11
            ranking.write_text(json.dumps(frame))
            conflict = command(guard, capsys, path, paper=True, ranking=ranking, exit_code=1)
            assert conflict["reason"] == "SESSION_ALREADY_PLANNED"
            guard.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T14:31:00Z"))
            guard.setattr(alpaca_paper.PaperClient, "request", Mock(side_effect=AssertionError("Unexpected broker call")))
            guard.setattr(sys, "argv", ["stocker_batch", "paper-morning"])
            assert main() == 1
            assert json.loads(capsys.readouterr().out)["reason"] == "PLAN_DISPUTED"
            guard.setattr(sys, "argv", ["stocker_batch", "review-plan", "--paper", first["request_id"],
                                       conflict["request_id"], "confirm-original", "--evidence", "verified-ranking"])
            assert main() == 0
            assert json.loads(capsys.readouterr().out)["status"] == "reviewed"
        assert parse_qs(urlparse(market.open.call_args_list[0].args[0].full_url).query)["symbols"] == ["DIA,QQQ"]
    assert market.open.call_count == 4

    accepted = {}
    presubmit = {
        "/v2/account": {"id": account, "currency": "USD", "cash": "99900", "trading_blocked": False, "account_blocked": False},
        "/v2/clock": {"timestamp": f"{TARGET}T09:31:00-05:00", "is_open": True, "next_close": f"{TARGET}T16:00:00-05:00"},
        "/v2/assets/DIA": {"symbol": "DIA", "class": "us_equity", "status": "active", "tradable": True, "fractionable": True},
        "/v2/orders?status=open&limit=500": [],
        "/v2/positions": [],
    }

    def respond(endpoint, *, order=None, allow_missing=False):
        if order is not None:
            assert (endpoint, order["side"], order["symbol"], order["notional"]) == ("/v2/orders", "buy", "DIA", "5000")
            assert not accepted, "The approved buy was sent twice"
            accepted.update(order, id="ea6c93df-d8f5-48f6-8388-b28b563ced18", status="partially_filled",
                            filled_qty="20", filled_avg_price="50", filled_at=None)
            raise SystemExit(74)
        if endpoint.startswith("/v2/orders:by_client_order_id?"):
            assert allow_missing
            if accepted:
                assert endpoint.endswith(accepted["client_order_id"])
            return accepted or None
        return presubmit[endpoint]

    broker = Mock(side_effect=respond)
    monkeypatch.setattr(alpaca_paper.PaperClient, "request", broker)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T14:31:00Z"))
    morning = ["stocker_batch", "paper-morning"]
    monkeypatch.setattr(sys, "argv", morning)
    with psycopg.connect(dsn, autocommit=True) as connection:
        overwrite = "UPDATE stocker_rebuild.close_runs SET result = %s WHERE request_id = %s"
        changed = {**first, "plan": {**first["plan"], "buys": {"SPY": "5000"}}}
        connection.execute(overwrite, (Jsonb(changed), first["request_id"]))
        assert main() == 1
        assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_ADMISSION_CAPTURE_MISMATCH"
        changed["plan"]["buys"] = {"DIA": "5001"}
        connection.execute(overwrite, (Jsonb(changed), first["request_id"]))
        assert main() == 1
        assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_CAPTURE_PLAN_MISMATCH"
        broker.assert_not_called()
        connection.execute(overwrite, (Jsonb(first), first["request_id"]))
        presubmit["/v2/positions"] = [{"symbol": "DIA", "qty": "0.25", "side": "long"}]
        assert main() == 1
        assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_ADMISSION_POSITION_EXISTS"
        assert connection.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (0,)
        presubmit["/v2/positions"] = [{"symbol": "QQQ", "qty": "1", "side": "long"}]
    with pytest.raises(SystemExit, match="74"):
        main()

    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T21:15:00Z"))
    for adjustment in ("raw", "split"):
        responses[adjustment]["bars"] = {symbol: [{"t": f"{TARGET}T05:00:00Z", "c": price}]
                                           for symbol, price in (("QQQ", 100), ("DIA", 50))}
    responses["raw"]["bars"]["DIA"][0].update(o=50, v=1000)
    following_selection = {}
    if ranked:
        close_frame = next_ranking(frame)
        close_frame["held_issuers"]["DIA"] = "ISSUER-C"
        close_frame["securities"]["C"]["raw_close"] = "50"
        close_frame["securities"]["D"]["ticker"] = "XLI"
        ranking = path.with_name("post-buy-ranking.json")
        ranking.write_text(json.dumps(close_frame))
        following_selection = {"ranking": ranking}
        scope_market_bars(market)
        for adjustment in ("raw", "split"):
            responses[adjustment]["bars"]["XLI"] = [{"t": f"{TARGET}T05:00:00Z", "c": 100}]
    assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1,
                   **following_selection)["reason"] == "OPENING_BUY_UNCONFIRMED"
    presubmit["/v2/positions"].append({"symbol": "DIA", "qty": "20", "side": "long"})
    monkeypatch.setattr(sys, "argv", morning)
    assert main() == EX_TEMPFAIL
    assert json.loads(capsys.readouterr().out)["filled_shares"] == "20"
    with monkeypatch.context() as guard:
        guard.setattr(alpaca_close, "select_candidate", Mock(side_effect=AssertionError("a partial buy ran ranking")))
        assert command(guard, capsys, session=TARGET, paper=True, exit_code=1,
                       **following_selection)["reason"] == "OPENING_BUY_UNCONFIRMED"
    assert market.open.call_count == 4

    accepted.update(status="filled", filled_qty="100", filled_at=PAPER_FILLED_AT)
    monkeypatch.setattr(sys, "argv", morning)
    assert main() == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["client_order_id"] == accepted["client_order_id"] and receipt["filled_shares"] == "100"
    assert sum(call.kwargs.get("order") is not None for call in broker.call_args_list) == 1
    with psycopg.connect(dsn, autocommit=True) as connection:
        update_receipt = "UPDATE stocker_rebuild.open_intents SET result = %s WHERE client_order_id = %s"
        for mismatch in ({"filled_at": "2026-12-01T14:31:30Z"}, {"filled_shares": "20"}):
            connection.execute(update_receipt, (Jsonb({**receipt, **mismatch}), receipt["client_order_id"]))
            assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1,
                           **following_selection)["reason"] == "OPENING_BUY_UNCONFIRMED"
        connection.execute(update_receipt, (Jsonb(receipt), receipt["client_order_id"]))

    broker_calls = broker.call_count
    if ranked:
        stale = {**close_frame, "held_issuers": frame["held_issuers"]}
        ranking.write_text(json.dumps(stale))
        assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1,
                       **following_selection)["reason"] == "PAPER_RANKING_BOOK_MISMATCH"
        assert market.open.call_count == 4
        ranking.write_text(json.dumps(close_frame))
    second = command(monkeypatch, capsys, session=TARGET, paper=True, **following_selection)
    assert second["plan"]["shadow_cash"] == "94945.05" and second["plan"]["shadow_nav"] == "99995.05"
    assert second["plan"]["holdings"]["DIA"] == {"shares": "99", "peak_signal_close": "50", "sessions_held": 0}
    with monkeypatch.context() as guard:
        guard.setattr(postgres, "plan_close", Mock(side_effect=AssertionError("PAPER buy rerun recalculated the shadow fill")))
        guard.setenv("STOCKER_PAPER_DSN", make_conninfo(dsn, options="-c default_transaction_read_only=on"))
        assert command(guard, capsys, session=TARGET, paper=True, **following_selection) == second
    if ranked:
        assert second["plan"]["buys"] == {"XLI": "4999.75"}
        assert price_requests(market, 4) == [("raw", "DIA"), ("raw", "QQQ,XLI"), ("split", "DIA,QQQ,XLI")]
        assert broker.call_count == broker_calls and market.open.call_count == 9
        monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-12-01T21:15:00Z"))
        assert command(monkeypatch, capsys, session="2026-12-01", paper=True, exit_code=1)["reason"] == "OPENING_BUY_UNCONFIRMED"
        assert market.open.call_count == 9
        return
    assert broker.call_count == broker_calls and market.open.call_count == 8

    following = "2026-12-01"
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{following}T14:31:00Z"))
    monkeypatch.setattr(sys, "argv", morning)
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "no_trade"
    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat(f"{following}T21:15:00Z"))
    for adjustment in ("raw", "split"):
        responses[adjustment]["bars"] = {symbol: [{"t": f"{following}T05:00:00Z", "c": price}]
                                           for symbol, price in (("QQQ", 100), ("DIA", 52))}
    with psycopg.connect(dsn, autocommit=True) as connection:
        changed = {**second, "plan": {**second["plan"], "shadow_cash": "89990.1"}}
        connection.execute(overwrite, (Jsonb(changed), second["request_id"]))
        assert command(monkeypatch, capsys, session=following, paper=True, exit_code=1)["reason"] == "PRIOR_CLOSE_PLAN_FINGERPRINT_MISMATCH"
        assert market.open.call_count == 8
        connection.execute(overwrite, (Jsonb(second), second["request_id"]))
    third = command(monkeypatch, capsys, session=following, paper=True)
    assert third["plan"]["shadow_cash"] == "94945.05"
    assert third["plan"]["holdings"]["DIA"] == {"shares": "99", "peak_signal_close": "52", "sessions_held": 1}
    assert broker.call_count == broker_calls + 1 and market.open.call_count == 12


@pytest.mark.parametrize(("case", "reason", "market_calls"), [
    ("old-history", "PAPER_RANKING_SESSION_MISMATCH", 0),
    ("wrong-book", "PAPER_RANKING_BOOK_MISMATCH", 0),
    ("wrong-price", "PAPER_RANKING_PRICE_MISMATCH", 3),
])
def test_paper_ranked_close_blocks_mismatched_inputs(admission_capture, monkeypatch, capsys, case, reason, market_calls):
    (dsn, path, _, _, market, _, _), ranking, frame = admission_capture
    if case == "old-history":
        frame["previous"][0]["session"] = "2026-11-19"
    elif case == "wrong-book":
        frame["held_issuers"] = {}
    else:
        frame["securities"]["C"]["raw_close"] = "99"
    ranking.write_text(json.dumps(frame))
    assert command(monkeypatch, capsys, path, paper=True, ranking=ranking, exit_code=1)["reason"] == reason
    assert not published(dsn)
    assert market.open.call_count == market_calls


@pytest.mark.parametrize("exit_due", [False, True], ids=["no-eligible-candidate", "exit-takes-precedence"])
def test_paper_ranked_close_without_an_admission(admission_capture, monkeypatch, capsys, exit_due):
    (dsn, path, prior, responses, market, _, account), ranking, frame = admission_capture
    if exit_due:
        prior["positions"]["QQQ"]["peak_signal_close"] = "150"
        path.write_text(json.dumps(prior))
    else:
        for row in frame["securities"].values():
            row.pop("signals", None)
        ranking.write_text(json.dumps(frame))
    for adjustment in ("raw", "split"):
        responses[adjustment]["bars"].pop("DIA")
    result = command(monkeypatch, capsys, path, paper=True, ranking=ranking)
    assert result["plan"].get("buys", {}) == {}
    assert result["plan"]["exits"] == ({"QQQ": "1"} if exit_due else {})
    frozen = published(dsn)[0][1]
    assert "admission_candidate" not in frozen
    assert frozen["rank_history"] == {
        "formation_started": True,
        "orders": [*frame["previous"][1:], {"session": SESSION, "order": list("ABCD") if exit_due else []}],
    }
    assert parse_qs(urlparse(market.open.call_args_list[0].args[0].full_url).query)["symbols"] == ["QQQ"]
    assert market.open.call_count == 4

    if not exit_due:
        broker = Mock(return_value={"id": account, "currency": "USD", "cash": "99900",
                                    "trading_blocked": False, "account_blocked": False})
        monkeypatch.setattr(alpaca_paper.PaperClient, "request", broker)
        monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T14:31:00Z"))
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-morning"])
        assert main() == 0
        assert json.loads(capsys.readouterr().out)["status"] == "no_trade"
        broker.assert_called_once_with("/v2/account")


def test_scheduled_open_skips_holidays_and_refuses_a_missing_plan(paper_capture, monkeypatch, capsys):
    dsn, _, _, _, market, coordinator, _ = paper_capture
    broker = Mock(side_effect=AssertionError("Unexpected broker request"))
    monkeypatch.setattr(alpaca_paper.PaperClient, "request", broker)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-morning"])
    for moment, expected_code, reason in (
        ("2026-11-26T14:31:00Z", 0, "NON_TRADING_DAY"),
        (f"{TARGET}T14:29:00Z", 0, "PAPER_MARKET_NOT_OPEN_FOR_SESSION"),
        (f"{TARGET}T14:31:00Z", 1, "NO_SAVED_PLAN"),
    ):
        monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(moment))
        assert main() == expected_code
        assert json.loads(capsys.readouterr().out)["reason"] == reason
    broker.assert_not_called()
    market.open.assert_not_called()
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT count(*) FROM stocker_rebuild.open_intents").fetchone() == (0,)
    with psycopg.connect(coordinator) as connection:
        assert connection.execute("SELECT count(*) FROM stocker_rebuild.paper_plan_approvals").fetchone() == (0,)


@pytest.mark.parametrize(("instant", "result", "called"), [
    ("2026-11-26T21:16:00Z", {"status": "skipped", "reason": "NON_TRADING_DAY"}, False),
    ("2026-11-27T18:14:59Z", {"status": "skipped", "reason": "ALPACA_CLOSE_NOT_READY"}, False),
    ("2026-11-27T18:15:00Z", {"status": "planned"}, True),
    ("2026-11-30T21:14:59Z", {"status": "skipped", "reason": "ALPACA_CLOSE_NOT_READY"}, False),
    ("2026-11-30T21:16:00Z", {"status": "planned"}, True),
])
def test_scheduled_evening_uses_the_exchange_close_and_data_delay(paper_capture, monkeypatch, capsys, instant, result, called):
    dsn, _, _, _, _, coordinator, _ = paper_capture
    now = datetime.fromisoformat(instant)
    monkeypatch.setattr(paper_evening, "utcnow", lambda: now)

    def plan(connection, session, *, paper_coordinator_dsn, ranking_directory, refresh_ranking):
        assert connection.info.dbname == conninfo_to_dict(dsn)["dbname"]
        assert session == now.date() and paper_coordinator_dsn == coordinator
        assert ranking_directory is None
        assert not refresh_ranking
        return {"status": "planned"}

    close = Mock(side_effect=plan)
    monkeypatch.setattr(paper_evening, "run_alpaca_close", close)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-evening"])
    assert main() == 0
    printed = json.loads(capsys.readouterr().out)
    assert {key: printed[key] for key in result} == result
    if called:
        close.assert_called_once()
    else:
        close.assert_not_called()


@pytest.mark.parametrize("refresh", [False, True], ids=["supplied", "automatic"])
def test_scheduled_ranked_close_carries_no_trade_history_and_reuses_the_plan(paper_capture, monkeypatch, capsys, refresh):
    dsn, prior, _, responses, market, _, account = paper_capture
    command(monkeypatch, capsys, prior, paper=True)
    directory = prior.with_name("daily-ranking")
    directory.mkdir()
    monkeypatch.setenv("STOCKER_PAPER_RANKING_DIR", str(directory))
    broker = Mock(return_value={"id": account, "currency": "USD", "cash": "1000",
                                "trading_blocked": False, "account_blocked": False})
    monkeypatch.setattr(alpaca_paper.PaperClient, "request", broker)
    axis = planning.closing_calendar(date.fromisoformat(TARGET))

    def evening(session):
        now = datetime.fromisoformat(f"{session}T21:16:00Z")
        monkeypatch.setattr(alpaca_close, "utcnow", lambda: now)
        monkeypatch.setattr(paper_evening, "utcnow", lambda: now)
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-evening"])

    def open_no_trade(session):
        monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{session}T14:31:00Z"))
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-morning"])
        assert main() == 0
        assert json.loads(capsys.readouterr().out)["status"] == "no_trade"

    def window(session):
        days = axis.sessions_window(session, -127).strftime("%Y-%m-%d").tolist()
        listings = {}
        for ticker, price in (("SPY", 700), ("QQQ", 640)):
            listings[ticker] = {"ticker": ticker, "issuer_id": ticker, "category": "ETF", "first_session": days[0],
                                "bars": [{"session": session, "raw_close": str(price), "signal_close": price, "volume": 1000000}]}
        prices = [100 + i + i % 2 for i in range(len(days))]
        listings["GROW"] = {
            "ticker": "GROW", "issuer_id": "GROW", "category": "Domestic Common Stock",
            "first_session": days[0], "bars": [
                {"session": day, "raw_close": str(value), "signal_close": value, "volume": 1000000}
                for day, value in zip(days, prices, strict=True)
            ],
        }
        return {"schema": "stocker.paper-price-window/1", "session": session, "securities": listings}

    evening(TARGET)
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "OPENING_RESULT_MISSING"
    open_no_trade(TARGET)
    evening(TARGET)
    assert main() == EX_TEMPFAIL
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_RANKING_WINDOW_MISSING"
    assert market.open.call_count == 4

    start = window(TARGET)
    start["seed"] = {"formation_started": False, "orders": [
        {"session": day, "order": []} for day in axis.sessions_window(TARGET, -5)[:-1].strftime("%Y-%m-%d")
    ]}
    file = directory / f"{TARGET}.json"
    file.write_text(json.dumps(start))
    closing_bars(responses, TARGET, spy=700, qqq=640)
    responses["announcements"] = [{"id": "cf5cf094-8728-45e3-a8e2-1250744fa0a3", "ca_type": "dividend",
                                  "ca_sub_type": "cash", "cash": "0.27", "old_rate": "1", "new_rate": "1",
                                  "initiating_symbol": "SPY", "target_symbol": "SPY", "ex_date": TARGET,
                                  "initiating_original_cusip": "78462F103", "target_original_cusip": "78462F103",
                                  "payable_date": "2026-12-02"}]
    assert main() == 0
    first = json.loads(capsys.readouterr().out)
    assert first["plan"].get("buys", {}) == {} and first["plan"]["exits"] == {}
    assert first["plan"]["shadow_cash"] == "1000" and first["plan"]["shadow_nav"] == "1670.135"
    assert first["plan"]["pending_dividends"] == {"SPY": "0.135"}
    assert market.open.call_count == 8

    file.unlink()
    with monkeypatch.context() as guard:
        guard.setattr(alpaca_close, "load_scheduled_ranking", Mock(side_effect=AssertionError("read a published window")))
        assert main() == 0
        assert json.loads(capsys.readouterr().out) == first
    assert market.open.call_count == 8
    if refresh:
        file.write_text(json.dumps(start))
        monkeypatch.setenv("STOCKER_PAPER_REFRESH_WINDOWS", "1")

    following = "2026-12-01"
    evening(following)
    assert main() == 1 and json.loads(capsys.readouterr().out)["reason"] == "OPENING_RESULT_MISSING"
    assert market.open.call_count == 8
    open_no_trade(following)
    evening(following)
    responses["announcements"] = []
    closing_bars(responses, following, spy=700, qqq=640)
    file = directory / f"{following}.json"
    later = window(following)
    file.write_text(json.dumps({**later, "seed": start["seed"]}))
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_RANKING_HISTORY_CONFLICT"
    assert market.open.call_count == 8

    if refresh:
        file.unlink()
        for adjustment in ("raw", "split"):
            bars = responses[adjustment]["bars"]
            bars["GROW"] = [{"t": f"{following}T05:00:00Z", "c": 228}]
            for row in bars.values():
                row[0]["v"] = 1000000
        scope_market_bars(market)
    else:
        file.write_text(json.dumps(later))
    assert main() == 0
    next_close = json.loads(capsys.readouterr().out)
    assert next_close["plan"].get("buys", {}) == {}
    assert next_close["plan"]["shadow_cash"] == "1000.135" and next_close["plan"]["shadow_receivables"] == "0"
    assert next_close["plan"]["pending_dividends"] == {}
    frozen = {target: payload for target, payload, _ in published(dsn)}["2026-12-02"]
    assert json.loads(frozen["ranking"])["previous"][-1] == {"session": TARGET, "order": ["GROW"]}
    assert market.open.call_count == 12
    if refresh:
        assert price_requests(market, 8) == [("raw", "GROW,QQQ,SPY"), ("split", "GROW,QQQ,SPY")]
        assert json.loads(file.read_text())["securities"]["GROW"]["bars"][-1]["session"] == following
        file.unlink()
        with monkeypatch.context() as guard:
            guard.setattr(alpaca_close, "publish_window", Mock(side_effect=AssertionError("refreshed a published window")))
            assert main() == 0
            assert json.loads(capsys.readouterr().out) == next_close
        assert market.open.call_count == 12

    after_gap = "2026-12-02"
    open_no_trade(after_gap)
    evening(after_gap)
    closing_bars(responses, after_gap, spy=700, qqq=640)
    monkeypatch.delenv("STOCKER_PAPER_RANKING_DIR")
    monkeypatch.delenv("STOCKER_PAPER_REFRESH_WINDOWS", raising=False)
    processing = {"symbol": "SPY", "cusip": "78462F103", "rate": 0.26, "payable_date": after_gap, "ex_date": TARGET}
    responses["actions"]["corporate_actions"] = {"cash_dividends": [processing]}
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_DIVIDEND_EVIDENCE_INCOMPLETE"
    processing["rate"] = 0.27
    with psycopg.connect(dsn, autocommit=True) as connection:
        query = f"UPDATE {postgres.TABLE} SET frozen_input = %s WHERE request_id = %s"
        ex_date_capture = next(frozen for day, frozen, _ in published(dsn) if day == following)
        corrupted = deepcopy(ex_date_capture)
        corrupted["snapshot"]["corporate_actions"][0]["cash_per_share"] = "0.30"
        connection.execute(query, (Jsonb(corrupted), first["request_id"]))
        assert main() == 1
        assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_DIVIDEND_HISTORY_INVALID"
        connection.execute(query, (Jsonb(ex_date_capture), first["request_id"]))
    assert main() == 0
    after_payment = json.loads(capsys.readouterr().out)
    assert after_payment["plan"]["shadow_cash"] == "1000.135" and "shadow_receivables" not in after_payment["plan"]
    assert main() == 0 and json.loads(capsys.readouterr().out) == after_payment
    following_gap = "2026-12-03"
    open_no_trade(following_gap)
    evening(following_gap)
    monkeypatch.setenv("STOCKER_PAPER_RANKING_DIR", str(directory))
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_RANKING_HISTORY_GAP"
    assert market.open.call_count == 20


def test_scheduled_open_blocks_fresh_orders_at_the_cutoff(paper_capture, monkeypatch, capsys):
    dsn, path, prior, _, market, _, _ = paper_capture
    prior["positions"]["SPY"]["peak_signal_close"] = "1010"
    path.write_text(json.dumps(prior))
    first = command(monkeypatch, capsys, path, paper=True)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-approve", TARGET, first["request_id"]])
    assert main() == 0
    capsys.readouterr()

    broker = Mock(side_effect=AssertionError("A late opening contacted the broker"))
    monkeypatch.setattr(alpaca_paper.PaperClient, "request", broker)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T14:45:00Z"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-morning"])
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_MARKET_WINDOW_ELAPSED"
    broker.assert_not_called()
    assert market.open.call_count == 4
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT count(*) FROM stocker_rebuild.open_intents").fetchone() == (0,)


def test_automatic_paper_cycle_recovers_a_buy_then_completes_a_no_trade_session(paper_capture, monkeypatch, capsys):
    dsn, path, prior, responses, market, _, account = paper_capture
    prior.update(cash="99900", peak_nav="100000",
                 positions={"QQQ": {**prior["positions"]["QQQ"], "shares": "1", "peak_signal_close": "100"}})
    path.write_text(json.dumps(prior))

    def quote(session, *, dia=None):
        for adjustment in ("raw", "split"):
            bars = {"QQQ": [{"t": f"{session}T05:00:00Z", "c": 100, "v": 1000000}]}
            if dia is not None:
                bars["DIA"] = [{"t": f"{session}T05:00:00Z", "c": dia, "o": 50, "v": 1000000}]
            responses[adjustment]["bars"] = bars

    quote(SESSION)
    command(monkeypatch, capsys, path, paper=True)
    scope_market_bars(market)
    directory = path.with_name("pilot-windows")
    directory.mkdir()
    monkeypatch.setenv("STOCKER_PAPER_RANKING_DIR", str(directory))
    monkeypatch.setenv("STOCKER_PAPER_REFRESH_WINDOWS", "1")
    calendar = planning.closing_calendar(date.fromisoformat(TARGET))
    days = list(calendar.sessions_window(TARGET, -127).strftime("%Y-%m-%d"))
    prices = [50 + i // 3 + i % 2 for i in range(len(days))]
    seed = {
        "schema": "stocker.paper-price-window/1", "session": TARGET,
        "seed": {"formation_started": True, "orders": [
            {"session": day, "order": []} for day in days[-5:-1]
        ]},
        "securities": {
            "Q": {"ticker": "QQQ", "issuer_id": "I-Q", "category": "ETF", "first_session": days[0],
                  "bars": [{"session": TARGET, "raw_close": "100", "signal_close": 100, "volume": 1000000}]},
            "D": {"ticker": "DIA", "issuer_id": "I-D", "category": "Domestic Common Stock", "first_session": days[0],
                  "bars": [{"session": day, "raw_close": str(price), "signal_close": price, "volume": 1000000}
                           for day, price in zip(days, prices, strict=True)]},
        },
    }
    (directory / f"{TARGET}.json").write_text(json.dumps(seed))

    buy_day = "2026-12-01"
    no_trade_day = "2026-12-02"
    accepted = {}
    preflight = {
        "/v2/account": {"id": account, "currency": "USD", "cash": "99900",
                        "trading_blocked": False, "account_blocked": False},
        "/v2/clock": {"timestamp": f"{buy_day}T09:31:00-05:00", "is_open": True, "next_close": f"{buy_day}T16:00:00-05:00"},
        "/v2/assets/DIA": {"symbol": "DIA", "class": "us_equity", "status": "active", "tradable": True, "fractionable": True},
        "/v2/orders?status=open&limit=500": [],
        "/v2/positions": [],
    }

    def respond(endpoint, *, order=None, allow_missing=False):
        if order is not None:
            assert not accepted, "The recovered order was submitted twice"
            assert (endpoint, order["symbol"], order["side"], order["notional"]) == ("/v2/orders", "DIA", "buy", "5000")
            accepted.update(order, id="ea6c93df-d8f5-48f6-8388-b28b563ced18", status="partially_filled",
                            filled_qty="20", filled_avg_price="50")
            raise SystemExit(74)
        if endpoint.startswith("/v2/orders:by_client_order_id?"):
            assert allow_missing
            if accepted:
                assert endpoint.endswith(accepted["client_order_id"])
            return accepted or None
        return preflight[endpoint]

    broker = Mock(side_effect=respond)
    monkeypatch.setattr(alpaca_paper.PaperClient, "request", broker)

    def morning(day):
        now = datetime.fromisoformat(f"{day}T14:31:00Z")
        monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-morning"])

    def evening(day):
        now = datetime.fromisoformat(f"{day}T21:16:00Z")
        monkeypatch.setattr(paper_evening, "utcnow", lambda: now)
        monkeypatch.setattr(alpaca_close, "utcnow", lambda: now)
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-evening"])

    morning(TARGET)
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "no_trade"
    evening(TARGET)
    quote(TARGET, dia=prices[-1])
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["plan"]["buys"] == {"DIA": "5000"}
    assert market.open.call_count == 8

    morning(buy_day)
    with pytest.raises(SystemExit, match="74"):
        main()
    quote(buy_day, dia=50)
    evening(buy_day)
    assert main() == EX_TEMPFAIL
    pending = json.loads(capsys.readouterr().out)
    assert pending["client_order_id"] == accepted["client_order_id"] and pending["filled_shares"] == "20"
    assert market.open.call_count == 8
    assert not (directory / f"{buy_day}.json").exists()
    assert {day for day, _, _ in published(dsn)} == {TARGET, buy_day}

    accepted.update(status="filled", filled_qty="100", filled_at=f"{buy_day}T14:32:00Z")
    assert main() == 0
    after_fill = json.loads(capsys.readouterr().out)
    assert after_fill["plan"]["holdings"]["DIA"]["shares"] == "99"
    assert after_fill["plan"]["shadow_cash"] == "94945.05" and after_fill["plan"].get("buys", {}) == {}
    assert price_requests(market, 8) == [("raw", "DIA,QQQ"), ("split", "DIA,QQQ")]
    assert market.open.call_count == 12
    broker_calls = broker.call_count
    assert main() == 0 and json.loads(capsys.readouterr().out) == after_fill
    assert broker.call_count == broker_calls and market.open.call_count == 12

    morning(no_trade_day)
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "no_trade"
    evening(no_trade_day)
    quote(no_trade_day, dia=52)
    assert main() == 0
    after_no_trade = json.loads(capsys.readouterr().out)
    assert after_no_trade["plan"]["holdings"]["DIA"] == {"shares": "99", "peak_signal_close": "52", "sessions_held": 1}
    assert after_no_trade["plan"]["shadow_cash"] == "94945.05"
    assert market.open.call_count == 16
    assert sum(call.kwargs.get("order") is not None for call in broker.call_args_list) == 1


def test_scheduled_open_cannot_approve_a_simulator_capture(capture, monkeypatch, capsys):
    dsn, path, prior, _, _ = capture
    run(dsn, "init-db")
    prior["positions"]["SPY"]["peak_signal_close"] = "1010"
    path.write_text(json.dumps(prior))
    assert command(monkeypatch, capsys, path)["plan"]["exits"] == {"SPY": "0.5"}
    monkeypatch.setenv("STOCKER_PAPER_DSN", dsn)
    monkeypatch.setenv("STOCKER_PAPER_COORDINATOR_DSN", dsn)
    monkeypatch.setenv(PAPER_BINDINGS[2], "c1d88e19-b0a9-4f6e-9836-1643b6f2d21b")
    broker = Mock(side_effect=AssertionError("A simulator journal contacted the PAPER broker"))
    monkeypatch.setattr(alpaca_paper.PaperClient, "request", broker)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(f"{TARGET}T14:31:00Z"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-morning"])
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_JOURNAL_NOT_INITIALIZED"
    broker.assert_not_called()


def test_paper_close_blocks_mismatched_exit_evidence_before_acquiring_data(paper_capture, recovered_paper_exit, monkeypatch, capsys):
    dsn, _, _, _, market, coordinator, _ = paper_capture
    first, settled, broker = recovered_paper_exit
    order_id = settled["client_order_id"]
    broker.reset_mock()
    with monkeypatch.context() as env:
        env.setenv(PAPER_BINDINGS[2], "c92d4912-3929-4bba-8124-be994ccfc082")
        assert command(env, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == "PAPER_JOURNAL_ACCOUNT_MISMATCH"

    with psycopg.connect(dsn, autocommit=True) as connection:
        update = "UPDATE stocker_rebuild.open_intents SET result = %s WHERE client_order_id = %s"
        for change, reason in (
            ({"status": "partial", "filled_shares": "0.25", "remaining_shares": "0.25"}, "OPENING_EXIT_UNCONFIRMED"),
            ({"remaining_shares": "0.1"}, "OPENING_EXIT_UNCONFIRMED"),
            ({"broker_order_id": ""}, "OPENING_EXIT_UNCONFIRMED"),
            ({"broker_status": "rejected"}, "OPENING_EXIT_UNCONFIRMED"),
            ({"filled_at": "2026-12-01T14:31:30Z"}, "OPENING_EXIT_UNCONFIRMED"),
            ({"filled_at": None}, "OPENING_EXIT_UNCONFIRMED"),
            ({"plan_approval_id": f"{first['request_id']}.{'0' * 64}"}, "PAPER_PLAN_APPROVAL_MISMATCH"),
        ):
            connection.execute(update, (Jsonb({**settled, **change}), order_id))
            assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == reason
        connection.execute(update, (Jsonb(settled), order_id))
        change_kind = "UPDATE stocker_rebuild.open_intents SET kind = %s WHERE client_order_id = %s"
        connection.execute(change_kind, ("opening", order_id))
        assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == "OPENING_EXIT_UNCONFIRMED"
        connection.execute(change_kind, ("paper_exit", order_id))
        other = {**settled, "client_order_id": "replacement", "shares": "0.25"}
        execution.save_intent(connection, other, shares=Decimal("0.25"), notional=None, kind="paper_exit",
                              previous_order_id=order_id)
        assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == "OPENING_EXIT_UNCONFIRMED"
        connection.execute("DELETE FROM stocker_rebuild.open_intents WHERE client_order_id = 'replacement'")

    with psycopg.connect(coordinator) as connection:
        connection.execute("DELETE FROM stocker_rebuild.paper_submission_claims WHERE client_order_id = %s", (order_id,))
    assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == "PAPER_EXIT_CLAIM_MISSING"
    assert [target for target, _, _ in published(dsn)] == [TARGET]
    assert market.open.call_count == 4
    broker.assert_not_called()


def test_complete_refused_capture_reuses_its_snapshot_and_result(capture, monkeypatch, capsys):
    dsn, path, prior, responses, opener = capture
    run(dsn, "init-db")
    prior["positions"]["SPY"]["sessions_held"] = 117
    path.write_text(json.dumps(prior))
    first = command(monkeypatch, capsys, path)
    assert json.loads(run(dsn, "simulate-open", TARGET).stdout)["status"] == "no_trade"

    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-11-30T21:15:00Z"))
    closing_bars(responses, TARGET, spy=704.5, qqq=639)
    refused = command(monkeypatch, capsys, session=TARGET, exit_code=1)
    assert refused["reason"] == "UNSUPPORTED_REVIEW"
    assert opener.open.call_count == 8
    with psycopg.connect(dsn) as connection:
        [(target, frozen, result)] = connection.execute("""
            SELECT outcome.target_session, rejected.frozen_input, outcome.result
            FROM stocker_rebuild.alpaca_rejected_captures AS rejected
            JOIN stocker_rebuild.close_runs AS outcome USING (request_id)
        """).fetchall()
        assert target is None and result == refused
        assert frozen["prior_plan_id"] == first["request_id"]
        assert frozen["snapshot"]["closes"]["SPY"] == {"raw": "704.5", "signal": "704.5"}
    assert [target for target, _, _ in published(dsn)] == [TARGET]
    assert json.loads(run(dsn, "simulate-open", "2026-12-01", exit_code=1).stdout)["reason"] == "NO_SAVED_PLAN"

    opener.open.side_effect = AssertionError("Retry of a complete rejected capture requested Alpaca data")
    monkeypatch.setattr(postgres, "plan_close", Mock(side_effect=AssertionError("Retry repeated the planner")))
    monkeypatch.setenv("STOCKER_PLANNING_DSN", make_conninfo(dsn, options="-c default_transaction_read_only=on"))
    assert command(monkeypatch, capsys, session=TARGET, exit_code=1) == refused
    assert opener.open.call_count == 8


def test_concurrent_seeds_for_different_sessions_publish_only_once(capture, monkeypatch):
    dsn, path, prior, _, opener = capture
    monkeypatch.setattr(alpaca_close, "utcnow", lambda: datetime.fromisoformat("2026-11-30T21:15:00Z"))
    provider_started, second_started, finish_first = Event(), Event(), Event()
    respond = opener.open.side_effect

    def paused_provider(request, *, timeout):
        if not provider_started.is_set():
            provider_started.set()
            assert finish_first.wait(10)
        return respond(request, timeout=timeout)

    def close(session, raw, name):
        with psycopg.connect(dsn, application_name=name) as connection:
            if name == "later_seed":
                second_started.set()
            return alpaca_close.run_alpaca_close(connection, date.fromisoformat(session), raw)

    opener.open.side_effect = paused_provider
    later_seed = json.dumps({**prior, "session": SESSION}).encode()
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(close, SESSION, path.read_bytes(), "first_seed")
        try:
            assert provider_started.wait(10)
            with psycopg.connect(dsn) as observer, pytest.raises(psycopg.errors.LockNotAvailable):
                observer.execute("LOCK TABLE stocker_rebuild.close_runs IN ROW EXCLUSIVE MODE NOWAIT")
            second = pool.submit(close, TARGET, later_seed, "later_seed")
            assert second_started.wait(10)
        finally:
            finish_first.set()
        assert first.result(timeout=10)["status"] == "planned"
        assert second.result(timeout=10)["reason"] == "ALPACA_BOOTSTRAP_ALREADY_PLANNED"
    assert opener.open.call_count == 4
    assert [target for target, _, _ in published(dsn)] == [TARGET]


@pytest.mark.parametrize(("initiator", "target"), [("SPY", ""), ("OTHER", "QQQ")])
def test_ex_date_announcement_blocks_even_when_no_action_was_processed(capture, monkeypatch, capsys, initiator, target):
    dsn, path, _, responses, opener = capture
    responses["announcements"] = [{
        "initiating_symbol": initiator, "target_symbol": target, "ca_type": "dividend",
        "ex_date": SESSION, "payable_date": "2026-12-01",
    }]
    assert command(monkeypatch, capsys, path, exit_code=1)["reason"] == "CORPORATE_ACTIONS_UNSUPPORTED"
    assert published(dsn) == []
    assert [urlparse(call.args[0].full_url).path for call in opener.open.call_args_list] == [
        "/v1/corporate-actions", "/v2/corporate_actions/announcements",
    ]


def test_unusable_announcements_block_publication(capture, monkeypatch, capsys):
    dsn, path, _, responses, opener = capture
    responses["announcements"] = [{"ex_date": SESSION}]
    assert command(monkeypatch, capsys, path, exit_code=1)["reason"] == "ALPACA_DATA_INVALID_RESPONSE"
    assert published(dsn) == []
    assert opener.open.call_count == 2


def test_unsettled_state_is_blocked_before_data_fetch_on_every_attempt(capture, monkeypatch, capsys):
    dsn, path, prior, _, opener = capture
    path.write_text(json.dumps({**prior, "receivables": "12.50"}))
    first = command(monkeypatch, capsys, path, exit_code=1)
    assert first["reason"] == "UNSUPPORTED_RECEIVABLE"
    assert command(monkeypatch, capsys, path, exit_code=1) == first
    assert published(dsn) == []
    opener.open.assert_not_called()


def test_equivalent_decimal_state_reuses_the_frozen_plan(capture, monkeypatch, capsys):
    dsn, path, prior, _, opener = capture
    first = command(monkeypatch, capsys, path)
    reformatted = {**prior, "cash": "1000.00", "receivables": "-0.00", "peak_nav": "1675.000"}
    reformatted["positions"] = {**prior["positions"], "SPY": {
        **prior["positions"]["SPY"], "shares": "0.500", "peak_signal_close": "705.000",
    }}
    path.write_text(json.dumps(reformatted))
    assert command(monkeypatch, capsys, path) == first
    assert opener.open.call_count == 4
    assert [(session, result) for session, _, result in published(dsn)] == [(TARGET, first)]


def test_unqualified_older_capture_is_not_reused(capture, monkeypatch, capsys):
    dsn, path, _, _, opener = capture
    command(monkeypatch, capsys, path)
    with psycopg.connect(dsn) as connection:
        connection.execute("""
            UPDATE stocker_rebuild.close_runs
            SET frozen_input = jsonb_set(frozen_input, '{snapshot,source}', '"alpaca-sip-close-v1"')
            WHERE target_session = %s
        """, (TARGET,))
    assert command(monkeypatch, capsys, path, exit_code=1)["reason"] == "SESSION_ALREADY_PLANNED"
    assert published(dsn)[0][1]["snapshot"]["source"] == "alpaca-sip-close-v1"
    assert opener.open.call_count == 4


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
        "snapshot": {"session": SESSION, "source": "alpaca-sip-close-v2", "corporate_actions": [],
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
        with psycopg.connect(dsn) as observer:
            grabbed = observer.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", execution.ACCOUNT_LOCK).fetchone()[0]
            assert not grabbed, "The account lock must precede the close lock"
        real_lock(connection, target)

    opener.open.side_effect = paused_provider
    monkeypatch.setattr(alpaca_close, "lock_close_session", observe_lock)

    def run(name):
        with psycopg.connect(dsn, application_name=name) as connection:
            if name == "second":
                second_worker_arrived.set()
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
    assert opener.open.call_count == 4
    assert len(published(dsn)) == 1


def test_retired_close_recovers_filled_sell_but_cannot_fund_next_close(
        paper_capture, interrupted_paper_exit, monkeypatch, capsys):
    dsn, path, prior, _, market, shared, _ = paper_capture
    first, accepted, broker, opening = interrupted_paper_exit
    prior["positions"]["SPY"]["peak_signal_close"] = "705"
    path.write_text(json.dumps(prior))
    conflict = command(monkeypatch, capsys, path, paper=True, exit_code=1)
    assert conflict["reason"] == "SESSION_ALREADY_PLANNED"
    args = ["stocker_batch", "review-plan", "--paper", first["request_id"], conflict["request_id"]]
    monkeypatch.setattr(sys, "argv", [*args, "retire", "--evidence", "verified-peak"])
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["decision"] == "retire"
    monkeypatch.setattr(sys, "argv", [*args, "confirm-original", "--evidence", "outdated"])
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "STALE_DISPUTE"

    monkeypatch.setattr(sys, "argv", opening)
    assert main() == 0
    recovered = json.loads(capsys.readouterr().out)
    assert recovered["status"] == "reconciled" and recovered["client_order_id"] == accepted["client_order_id"]
    assert sum(call.kwargs.get("order") is not None for call in broker.call_args_list) == 1
    broker.reset_mock()
    assert main() == 0 and json.loads(capsys.readouterr().out) == recovered
    assert command(monkeypatch, capsys, session=TARGET, paper=True, exit_code=1)["reason"] == "PLAN_DISPUTED"
    broker.assert_not_called()
    assert market.open.call_count == 4 and len(published(dsn)) == 1
    with psycopg.connect(shared) as connection:
        assert connection.execute("SELECT client_order_id FROM stocker_rebuild.paper_submission_claims").fetchall() == [
            (accepted["client_order_id"],)
        ]


def test_dispute_prevents_a_new_no_trade_receipt(paper_capture, monkeypatch, capsys):
    dsn, path, prior, _, market, _, _ = paper_capture
    saved = command(monkeypatch, capsys, path, paper=True)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-approve", TARGET, saved["request_id"]])
    assert main() == 0
    approval = json.loads(capsys.readouterr().out)["plan_approval_id"]
    prior["positions"]["SPY"]["peak_signal_close"] = "1010"
    path.write_text(json.dumps(prior))
    assert command(monkeypatch, capsys, path, paper=True, exit_code=1)["reason"] == "SESSION_ALREADY_PLANNED"
    broker = Mock(side_effect=AssertionError("Disputed no-trade must not contact the broker"))
    monkeypatch.setattr(alpaca_paper.PaperClient, "request", broker)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", TARGET, approval])
    assert main() == 1 and json.loads(capsys.readouterr().out)["reason"] == "PLAN_DISPUTED"
    assert market.open.call_count == 4
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT count(*) FROM stocker_rebuild.open_preflight").fetchone() == (0,)
