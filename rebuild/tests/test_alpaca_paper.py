from email.message import Message
from io import BytesIO
import json
import sys
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from urllib.request import BaseHandler, ProxyHandler, build_opener
from urllib.response import addinfourl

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
