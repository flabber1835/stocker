from email.message import Message
from io import BytesIO
import json
import sys
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from urllib.request import BaseHandler, ProxyHandler, build_opener
from urllib.response import addinfourl

import psycopg
import pytest

from stocker_batch import alpaca_paper
from stocker_batch.__main__ import main

PAPER = "https://paper-api.alpaca.markets"
EXPECTED_ID = "32870ac1-d9cd-48e6-bfdd-ef1969f5992e"
OTHER_ID = "f1055b31-d8fc-4301-9922-0c711bc0a312"
ACCOUNT = {"id": EXPECTED_ID, "account_number": "unused-private-field", "cash": "50000.01", "currency": "USD"}
POSITION = {"symbol": "ALPHA", "qty": "1.250000001", "side": "long"}
ORDER = {"id": "391d2e32-c67b-409a-8c17-712f7f3b3a55", "client_order_id": "stock-order-1",
         "symbol": "BRAVO", "side": "buy", "status": "partially_filled"}
SESSION = "2026-11-27"
TRADING_ACCOUNT = {**ACCOUNT, "trading_blocked": False, "account_blocked": False}
CLOCK = {"timestamp": "2026-11-27T09:31:00-05:00", "is_open": True}
ASSET = {"symbol": "SPY", "class": "us_equity", "status": "active", "tradable": True, "fractionable": True}


@pytest.fixture
def paper_cli(monkeypatch):
    monkeypatch.setenv("STOCKER_ALPACA_PAPER_KEY_ID", "test-paper-key")
    monkeypatch.setenv("STOCKER_ALPACA_PAPER_SECRET_KEY", "test-paper-secret")
    monkeypatch.setenv("STOCKER_ALPACA_PAPER_ACCOUNT_ID", EXPECTED_ID)
    monkeypatch.delenv("STOCKER_PLANNING_DSN", raising=False)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "observe-paper"])
    opener = Mock()
    monkeypatch.setattr(alpaca_paper, "build_opener", Mock(return_value=opener))
    return opener.open


def response(payload):
    return BytesIO(json.dumps(payload).encode())


def requested_urls(transport):
    return [call.args[0].full_url for call in transport.call_args_list]


@pytest.mark.parametrize("has_book", [False, True], ids=["empty-account", "positions-and-orders"])
def test_cli_reads_each_paper_endpoint_once(paper_cli, capsys, has_book):
    paper_cli.side_effect = [response(ACCOUNT), response([POSITION] if has_book else []),
                            response([ORDER] if has_book else [])]

    assert main() == 0
    assert json.loads(capsys.readouterr().out) == {
        "status": "observed", "cash_usd": "50000.01", "open_orders": [ORDER] if has_book else [],
        "positions": [{"symbol": "ALPHA", "shares": "1.250000001", "side": "long"}] if has_book else [],
    }
    assert requested_urls(paper_cli) == [
        f"{PAPER}/v2/account", f"{PAPER}/v2/positions", f"{PAPER}/v2/orders?status=open&limit=500",
    ]
    for call in paper_cli.call_args_list:
        request, = call.args
        assert request.get_method() == "GET"
        assert {key.lower(): value for key, value in request.header_items()} == {
            "accept": "application/json", "apca-api-key-id": "test-paper-key", "apca-api-secret-key": "test-paper-secret",
        }
        assert call.kwargs == {"timeout": 10}


def test_wrong_account_blocks_before_reading_positions_or_orders(paper_cli, capsys):
    paper_cli.return_value = response({**ACCOUNT, "id": OTHER_ID})

    assert main() == 1
    assert json.loads(capsys.readouterr().out) == {"status": "blocked", "reason": "PAPER_ACCOUNT_MISMATCH"}
    assert requested_urls(paper_cli) == [f"{PAPER}/v2/account"]


def test_unavailable_positions_exit_without_retry_or_partial_output(paper_cli, capsys):
    paper_cli.side_effect = [response(ACCOUNT), URLError("test private transport message")]

    assert main() == 1
    assert json.loads(capsys.readouterr().out) == {"status": "blocked", "reason": "PAPER_BROKER_UNAVAILABLE"}
    assert requested_urls(paper_cli) == [f"{PAPER}/v2/account", f"{PAPER}/v2/positions"]


def test_access_failure_reports_no_response_body(paper_cli, capsys):
    paper_cli.side_effect = HTTPError(f"{PAPER}/v2/account", 403, "denied", None, response({"message": "private"}))

    assert main() == 1
    assert json.loads(capsys.readouterr().out) == {"status": "blocked", "reason": "PAPER_ACCESS_DENIED"}
    assert requested_urls(paper_cli) == [f"{PAPER}/v2/account"]


def test_missing_dedicated_key_does_not_use_generic_credentials(paper_cli, monkeypatch, capsys):
    monkeypatch.delenv("STOCKER_ALPACA_PAPER_KEY_ID")
    monkeypatch.setenv("APCA_API_KEY_ID", "other-account-key")

    assert main() == 1
    assert json.loads(capsys.readouterr().out) == {
        "status": "blocked", "reason": "PAPER_BINDING_MISSING", "missing": ["STOCKER_ALPACA_PAPER_KEY_ID"],
    }
    paper_cli.assert_not_called()


@pytest.mark.parametrize("invalid_id", ["invalid", "00000000-0000-0000-0000-000000000000"])
def test_invalid_expected_account_id_blocks_before_http(paper_cli, monkeypatch, capsys, invalid_id):
    monkeypatch.setenv("STOCKER_ALPACA_PAPER_ACCOUNT_ID", invalid_id)

    assert main() == 1
    assert json.loads(capsys.readouterr().out) == {"status": "blocked", "reason": "PAPER_ACCOUNT_ID_INVALID"}
    paper_cli.assert_not_called()


def test_invalid_position_quantity_blocks_without_reading_orders(paper_cli, capsys):
    paper_cli.side_effect = [response(ACCOUNT), response([{**POSITION, "qty": "NaN"}])]

    assert main() == 1
    assert json.loads(capsys.readouterr().out) == {"status": "blocked", "reason": "PAPER_RESPONSE_INVALID"}
    assert requested_urls(paper_cli) == [f"{PAPER}/v2/account", f"{PAPER}/v2/positions"]


def test_a_full_open_order_page_is_reported_as_incomplete(paper_cli, capsys):
    paper_cli.side_effect = [response(ACCOUNT), response([]), response([ORDER] * 500)]

    assert main() == 1
    assert json.loads(capsys.readouterr().out) == {"status": "blocked", "reason": "PAPER_OPEN_ORDERS_INCOMPLETE"}
    assert paper_cli.call_count == 3


def test_paper_transport_refuses_redirects(paper_cli, monkeypatch, capsys):
    requests = []

    class LocalRedirect(BaseHandler):
        handler_order = 100

        def https_open(self, request):
            requests.append(request.full_url)
            if len(requests) != 1:
                pytest.fail("Paper transport followed a redirect")
            headers = Message()
            headers["Location"] = "https://api.alpaca.markets/v2/account"
            redirected = addinfourl(BytesIO(b""), headers, request.full_url, 302)
            redirected.msg = "Found"
            return redirected

    monkeypatch.setattr(alpaca_paper, "build_opener", lambda *handlers: build_opener(
        ProxyHandler({}), LocalRedirect(), *handlers,
    ))

    assert main() == 1
    assert json.loads(capsys.readouterr().out) == {"status": "blocked", "reason": "PAPER_BROKER_UNAVAILABLE"}
    assert requests == [f"{PAPER}/v2/account"]


@pytest.fixture
def paper_db(disposable_database, monkeypatch):
    monkeypatch.setenv("STOCKER_PAPER_DSN", disposable_database)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "init-paper-db"])
    assert main() == 0
    return disposable_database


def read_intents(dsn):
    with psycopg.connect(dsn) as connection:
        return connection.execute("SELECT result FROM stocker_rebuild.open_intents").fetchall()


@pytest.mark.parametrize("crash", [False, True])
def test_paper_buy_journals_before_submitting_and_recovers_original_order(paper_db, paper_cli, monkeypatch,
                                                                        capsys, crash):
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", SESSION, "SPY"])
    plan_checks = iter([
        ("/v2/account", TRADING_ACCOUNT), ("/v2/clock", CLOCK), ("/v2/assets/SPY", ASSET),
        ("/v2/positions", []), ("/v2/orders?status=open&limit=500", []),
    ])
    accepted = {}

    def broker(request, *, timeout):
        assert timeout == 10
        if request.get_method() == "POST":
            assert request.full_url == f"{PAPER}/v2/orders"
            assert not accepted, "The same buy reached Alpaca twice"
            ((pending,),) = read_intents(paper_db)
            assert pending["status"] == "unknown"
            payload = json.loads(request.data)
            assert payload == {
                "client_order_id": pending["client_order_id"], "symbol": "SPY", "side": "buy",
                "notional": "100", "type": "market", "time_in_force": "day",
            }
            assert len(payload["client_order_id"]) <= 48
            accepted.update(payload, id=ORDER["id"], status="filled", filled_qty="0.2", filled_avg_price="500")
            if crash:
                raise SystemExit(71)
            return response(accepted)
        path, payload = next(plan_checks)
        assert request.full_url == f"{PAPER}{path}"
        return response(payload)

    paper_cli.side_effect = broker
    if crash:
        with pytest.raises(SystemExit, match="71"):
            main()
        assert read_intents(paper_db)[0][0]["status"] == "unknown"
        paper_cli.reset_mock(side_effect=True)
        lookup = f"{PAPER}/v2/orders:by_client_order_id?client_order_id={accepted['client_order_id']}"
        paper_cli.side_effect = [response(ACCOUNT), response(accepted)]

    assert main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["client_order_id"] == accepted["client_order_id"]
    assert result["status"] == "reconciled"
    assert result["filled_shares"] == "0.2"
    assert read_intents(paper_db) == [(result,)]
    if crash:
        assert requested_urls(paper_cli) == [f"{PAPER}/v2/account", lookup]
        assert all(call.args[0].get_method() == "GET" for call in paper_cli.call_args_list)
    else:
        assert paper_cli.call_count == 6
    paper_cli.reset_mock()
    assert main() == 0
    assert json.loads(capsys.readouterr().out) == result
    paper_cli.assert_not_called()

    monkeypatch.setenv("STOCKER_ALPACA_PAPER_ACCOUNT_ID", OTHER_ID)
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_JOURNAL_ACCOUNT_MISMATCH"
    paper_cli.assert_not_called()

    monkeypatch.setenv("STOCKER_PLANNING_DSN", paper_db)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "simulate-open", SESSION])
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "JOURNAL_BOUND_TO_PAPER"
    assert read_intents(paper_db) == [(result,)]


def test_paper_buy_keeps_unknown_when_lookup_has_no_evidence(paper_db, paper_cli, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", SESSION, "SPY"])
    paper_cli.side_effect = [response(item) for item in (TRADING_ACCOUNT, CLOCK, ASSET, [], [])] + [
        URLError("connection lost during submission"),
    ]
    assert main() == 1
    pending = read_intents(paper_db)[0][0]
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_BROKER_UNAVAILABLE"
    paper_cli.reset_mock(side_effect=True)
    paper_cli.side_effect = [response(ACCOUNT), HTTPError("", 404, "not found", None, None)]

    assert main() == 1
    assert json.loads(capsys.readouterr().out) == {**pending, "reason": "PAPER_ORDER_NOT_FOUND"}
    assert read_intents(paper_db) == [(pending,)]
    assert [call.args[0].get_method() for call in paper_cli.call_args_list] == ["GET", "GET"]


def test_paper_buy_keeps_partial_fill_when_the_remainder_is_canceled(paper_db, paper_cli, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", SESSION, "SPY"])
    checks = iter([TRADING_ACCOUNT, CLOCK, ASSET, [], []])

    def broker(request, *, timeout):
        if request.get_method() == "POST":
            return response({**json.loads(request.data), "id": ORDER["id"], "status": "partially_filled",
                             "filled_qty": "0.1", "filled_avg_price": "500"})
        return response(next(checks))

    paper_cli.side_effect = broker
    assert main() == 1
    partial = json.loads(capsys.readouterr().out)
    assert partial["status"] == "unknown"
    assert partial["filled_shares"] == "0.1"
    assert read_intents(paper_db) == [(partial,)]

    edited_order = {"id": ORDER["id"], "client_order_id": partial["client_order_id"], "symbol": "SPY",
                    "side": "buy", "status": "canceled", "filled_qty": "0.1", "filled_avg_price": "500",
                    "type": "market", "time_in_force": "day", "notional": "100"}
    paper_cli.side_effect = [response(ACCOUNT), response({**edited_order, "notional": "200"})]
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_ORDER_EVIDENCE_MISMATCH"
    assert read_intents(paper_db) == [(partial,)]

    paper_cli.side_effect = [response(ACCOUNT), response(edited_order)]
    assert main() == 1
    canceled = {**partial, "status": "partial", "reason": "PAPER_ORDER_CANCELED", "broker_status": "canceled"}
    assert json.loads(capsys.readouterr().out) == canceled
    assert read_intents(paper_db) == [(canceled,)]
    paper_cli.reset_mock()
    assert main() == 1
    assert json.loads(capsys.readouterr().out) == canceled
    paper_cli.assert_not_called()


@pytest.mark.parametrize(("account", "clock", "reason", "calls"), [
    ({**TRADING_ACCOUNT, "id": OTHER_ID}, CLOCK, "PAPER_ACCOUNT_MISMATCH", 1),
    ({**TRADING_ACCOUNT, "cash": "99.99"}, CLOCK, "INSUFFICIENT_CASH", 1),
    (TRADING_ACCOUNT, {**CLOCK, "is_open": False}, "PAPER_MARKET_NOT_OPEN_FOR_SESSION", 2),
])
def test_paper_buy_checks_account_cash_and_session_before_order(paper_db, paper_cli, monkeypatch, capsys,
                                                               account, clock, reason, calls):
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", SESSION, "SPY"])
    paper_cli.side_effect = [response(account), response(clock)]

    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == reason
    assert paper_cli.call_count == calls
    assert read_intents(paper_db) == []
