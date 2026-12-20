from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import BaseHandler, ProxyHandler, build_opener
from urllib.response import addinfourl

import psycopg
import pytest

from stocker_batch import alpaca_paper, paper_buy, paper_open, paper_orders, paper_sell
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
CLOCK = {"timestamp": "2026-11-27T09:31:00-05:00", "is_open": True, "next_close": "2026-11-27T13:00:00-05:00"}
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


def test_paper_transport_has_no_database_dependency():
    subprocess.run([sys.executable, "-B", "-c",
                    "import sys, stocker_batch.alpaca_paper; assert 'stocker_batch.postgres' not in sys.modules"],
                   cwd=Path(__file__).resolve().parents[1], check=True)


@pytest.mark.parametrize("payload", [
    b'{"cash":"1","cash":"100"}',
    b'[{"status":"blocked","status":"ACTIVE"}]',
    b'{"order":{"replaced_by":"prior","replaced_by":null}}',
])
def test_protocol_rejects_duplicate_fields_before_validation(paper_cli, payload):
    client = alpaca_paper.client_from_environment()
    paper_cli.return_value = BytesIO(payload)
    with pytest.raises(alpaca_paper.PaperReadBlocked, match="PAPER_RESPONSE_INVALID"):
        client.request("/v2/account")


def test_ambiguous_submission_does_not_release_intent(paper_db, paper_cli, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", SESSION, "SPY"])
    before = Mock(side_effect=new_buy_responses())

    def broker(request, *, timeout):
        if request.get_method() != "POST":
            return before()
        row = dict(json.loads(request.data), id=ORDER["id"], status="new", filled_qty="0", replaced_by=None)
        return BytesIO(b'{"replaced_by":"prior",' + json.dumps(row).encode()[1:])

    paper_cli.side_effect = broker
    assert main() == 1
    pending = read_intents(paper_db)[0][0]
    assert pending["status"] == "unknown"
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_RESPONSE_INVALID"
    assert sum(c.args[0].get_method() == "POST" for c in paper_cli.call_args_list) == 1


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
def make_paper_db(disposable_databases, monkeypatch):
    def create():
        dsn = disposable_databases()
        monkeypatch.setenv("STOCKER_PAPER_DSN", dsn)
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "init-paper-db"])
        assert main() == 0
        return dsn

    return create


@pytest.fixture
def paper_db(make_paper_db):
    return make_paper_db()


def read_intents(dsn):
    with psycopg.connect(dsn) as connection:
        return connection.execute("SELECT result FROM stocker_rebuild.open_intents").fetchall()


def order_not_found():
    return HTTPError("", 404, "not found", None, None)


def new_buy_responses(clock=CLOCK):
    return [response(TRADING_ACCOUNT), order_not_found(), response(clock), response(ASSET), response([]), response([])]


@pytest.mark.parametrize("crash", [False, True])
def test_paper_buy_journals_before_submitting_and_recovers_original_order(paper_db, paper_cli, monkeypatch,
                                                                        capsys, crash):
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", SESSION, "SPY"])
    preflight = Mock(side_effect=new_buy_responses())
    accepted = {}
    queried_ids = []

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
            assert queried_ids == [payload["client_order_id"]]
            accepted.update(payload, id=ORDER["id"], status="filled", filled_qty="0.2", filled_avg_price="500")
            if crash:
                raise SystemExit(71)
            return response(accepted)
        url = urlsplit(request.full_url)
        if url.path == "/v2/orders:by_client_order_id":
            queried_ids.extend(parse_qs(url.query)["client_order_id"])
        return preflight()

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
        assert requested_urls(paper_cli) == [
            f"{PAPER}/v2/account", f"{PAPER}/v2/orders:by_client_order_id?client_order_id={result['client_order_id']}",
            f"{PAPER}/v2/clock", f"{PAPER}/v2/assets/SPY", f"{PAPER}/v2/positions",
            f"{PAPER}/v2/orders?status=open&limit=500", f"{PAPER}/v2/orders",
        ]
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
    paper_cli.side_effect = [*new_buy_responses(), URLError("connection lost during submission")]
    assert main() == 1
    pending = read_intents(paper_db)[0][0]
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_BROKER_UNAVAILABLE"
    paper_cli.reset_mock(side_effect=True)
    paper_cli.side_effect = [response(ACCOUNT), order_not_found()]

    assert main() == 1
    assert json.loads(capsys.readouterr().out) == {**pending, "reason": "PAPER_ORDER_NOT_FOUND"}
    assert read_intents(paper_db) == [(pending,)]
    assert [call.args[0].get_method() for call in paper_cli.call_args_list] == ["GET", "GET"]


def test_paper_buy_keeps_partial_fill_when_the_remainder_is_canceled(paper_db, paper_cli, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", SESSION, "SPY"])
    preflight = Mock(side_effect=new_buy_responses())

    def broker(request, *, timeout):
        if request.get_method() == "POST":
            return response({**json.loads(request.data), "id": ORDER["id"], "status": "partially_filled",
                             "filled_qty": "0.1", "filled_avg_price": "500"})
        return preflight()

    paper_cli.side_effect = broker
    assert main() == 1
    partial = json.loads(capsys.readouterr().out)
    assert partial["status"] == "unknown"
    assert partial["filled_shares"] == "0.1"
    assert read_intents(paper_db) == [(partial,)]

    edited_order = {"id": ORDER["id"], "client_order_id": partial["client_order_id"], "symbol": "SPY",
                    "side": "buy", "status": "canceled", "filled_qty": "0.1", "filled_avg_price": "500",
                    "type": "market", "time_in_force": "day", "notional": "100"}
    for change in [{"notional": "200"}, {"filled_qty": "2"}]:
        paper_cli.side_effect = [response(ACCOUNT), response({**edited_order, **change})]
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
    ({**TRADING_ACCOUNT, "cash": "99.99"}, CLOCK, "INSUFFICIENT_CASH", 2),
    (TRADING_ACCOUNT, {**CLOCK, "is_open": False}, "PAPER_MARKET_NOT_OPEN_FOR_SESSION", 3),
    (TRADING_ACCOUNT, {**CLOCK, "timestamp": "2026-11-27T12:59:59-05:00"}, "PAPER_MARKET_WINDOW_ELAPSED", 3),
])
def test_paper_buy_checks_account_cash_and_session_before_order(paper_db, paper_cli, monkeypatch, capsys,
                                                               account, clock, reason, calls):
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", SESSION, "SPY"])
    paper_cli.side_effect = [response(account), order_not_found(), response(clock)]

    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == reason
    assert paper_cli.call_count == calls
    assert read_intents(paper_db) == []


@pytest.mark.parametrize(("session", "symbol"), [(SESSION, "SPY"), ("2026-11-30", "SPY"), (SESSION, "QQQ")],
                         ids=["same-order", "different-session", "different-symbol"])
def test_replacement_paper_journal_recovers_account_order_id(paper_db, make_paper_db, paper_cli, monkeypatch, capsys,
                                                            session, symbol):
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", SESSION, "SPY"])
    preflight = Mock(side_effect=new_buy_responses())
    submitted = {}

    def first_order(request, *, timeout):
        if request.get_method() == "POST":
            submitted.update(json.loads(request.data), id=ORDER["id"], status="filled",
                             filled_qty="0.2", filled_avg_price="500")
            raise SystemExit(71)
        return preflight()

    paper_cli.side_effect = first_order
    with pytest.raises(SystemExit, match="71"):
        main()
    original = read_intents(paper_db)[0][0]
    assert original["status"] == "unknown"

    replacement = make_paper_db()
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", session, symbol])
    paper_cli.reset_mock(side_effect=True)
    paper_cli.side_effect = [response(TRADING_ACCOUNT), response(submitted)]

    assert main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result == {"status": "blocked", "reason": "PAPER_BUY_ALREADY_AT_BROKER", "target_session": session,
                      "client_order_id": original["client_order_id"], "broker_order_id": submitted["id"]}
    assert requested_urls(paper_cli) == [
        f"{PAPER}/v2/account", f"{PAPER}/v2/orders:by_client_order_id?client_order_id={submitted['client_order_id']}",
    ]
    assert [call.args[0].get_method() for call in paper_cli.call_args_list] == ["GET", "GET"]
    assert read_intents(replacement) == []
    assert read_intents(paper_db) == [(original,)]


def test_empty_paper_journal_blocks_when_lookup_returns_no_order_evidence(paper_db, paper_cli, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", SESSION, "SPY"])
    paper_cli.side_effect = [response(TRADING_ACCOUNT), response(None)]

    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_RESPONSE_INVALID"
    assert [call.args[0].get_method() for call in paper_cli.call_args_list] == ["GET", "GET"]
    assert read_intents(paper_db) == []


@pytest.mark.parametrize("delay", ["preflight", "journal"])
def test_paper_buy_stops_when_the_submission_deadline_passes(paper_db, paper_cli, monkeypatch, capsys, delay):
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", SESSION, "SPY"])
    near_close = {**CLOCK, "timestamp": "2026-11-27T12:58:55-05:00"}
    preflight = Mock(side_effect=new_buy_responses(near_close))
    elapsed = 0.0
    monkeypatch.setattr(paper_orders, "monotonic", lambda: elapsed)
    save_intent = paper_buy.save_intent

    def broker(request, *, timeout):
        nonlocal elapsed
        assert request.get_method() == "GET", "A market order was dispatched after the deadline"
        if delay == "preflight" and "status=open" in request.full_url:
            elapsed = 66.0
        return preflight()

    def delayed_intent(*args, **kwargs):
        nonlocal elapsed
        intent = save_intent(*args, **kwargs)
        elapsed = 66.0
        return intent

    if delay == "journal":
        monkeypatch.setattr(paper_buy, "save_intent", delayed_intent)
    paper_cli.side_effect = broker

    assert main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "blocked"
    assert result["reason"] == "PAPER_MARKET_WINDOW_ELAPSED"
    assert paper_cli.call_count == 6
    assert read_intents(paper_db) == ([(result,)] if delay == "journal" else [])


@pytest.mark.parametrize(("shares", "price", "reconciled"), [
    ("2", "500", False),
    ("0.19996", "500", False),
    ("0.19999", "500", True),
    ("0.140891311", "709.696", True),
], ids=["overfilled", "two-cents-short", "cent-rounding", "alpaca-share-precision"])
def test_paper_buy_checks_reported_fill_value(paper_db, paper_cli, monkeypatch, capsys, shares, price, reconciled):
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", SESSION, "SPY"])
    preflight = Mock(side_effect=new_buy_responses())

    def broker(request, *, timeout):
        if request.get_method() == "POST":
            return response({**json.loads(request.data), "id": ORDER["id"], "status": "filled",
                             "filled_qty": shares, "filled_avg_price": price})
        return preflight()

    paper_cli.side_effect = broker
    assert main() == int(not reconciled)
    result = json.loads(capsys.readouterr().out)
    ((pending,),) = read_intents(paper_db)
    if reconciled:
        assert pending == result
        assert result["status"] == "reconciled"
        assert result["filled_shares"] == shares
        assert result["fill_price"] == price
    else:
        assert pending["status"] == "unknown"
        assert result == {**pending, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}


EXIT_SHARES = "0.140891311"
EXIT_POSITION = {"symbol": "SPY", "qty": EXIT_SHARES, "side": "long"}
EXIT_BROKER_ID = "d8325f30-4919-4edd-ac46-c4982b7fa14c"


def seed_paper_exit(paper_cli, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", SESSION, "SPY"])
    checks = Mock(side_effect=new_buy_responses())

    def broker(request, *, timeout):
        if request.get_method() == "POST":
            return response({**json.loads(request.data), "id": ORDER["id"], "status": "filled",
                             "filled_qty": EXIT_SHARES, "filled_avg_price": "709.696"})
        return checks()

    paper_cli.side_effect = broker
    assert main() == 0
    bought = json.loads(capsys.readouterr().out)
    paper_cli.reset_mock(side_effect=True)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-sell", SESSION, "SPY"])
    return bought


def sell_preflight(position=EXIT_POSITION, clock=CLOCK):
    return [response(TRADING_ACCOUNT), order_not_found(), response(clock), response(ASSET),
            response([]), response([position, POSITION])]


@pytest.mark.parametrize("crash", [False, True], ids=["full-fill", "old-journal-crash-recovery"])
def test_paper_sell_drains_exact_shares_and_reuses_original_order(paper_db, paper_cli, monkeypatch, capsys, crash):
    bought = seed_paper_exit(paper_cli, monkeypatch, capsys)
    if crash:
        with psycopg.connect(paper_db) as connection:
            connection.execute("ALTER TABLE stocker_rebuild.open_intents DROP COLUMN previous_order_id, DROP COLUMN kind")
            connection.execute("""
                ALTER TABLE stocker_rebuild.open_intents ADD CONSTRAINT open_intents_plan_request_id_key
                UNIQUE (plan_request_id)
            """)
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "init-paper-db"])
        assert main() == 0
        assert read_intents(paper_db) == [(bought,)]
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-sell", SESSION, "SPY"])

    checks = Mock(side_effect=sell_preflight())
    submitted = {}

    def broker(request, *, timeout):
        if request.get_method() == "POST":
            assert not submitted, "The same sale was submitted twice"
            payload = json.loads(request.data)
            assert payload == {"client_order_id": payload["client_order_id"], "symbol": "SPY", "side": "sell",
                               "qty": EXIT_SHARES, "type": "market", "time_in_force": "day"}
            intents = {result["client_order_id"]: result for result, in read_intents(paper_db)}
            assert intents[bought["client_order_id"]] == bought
            pending = intents[payload["client_order_id"]]
            assert pending["status"] == "unknown"
            assert pending["plan_request_id"] == bought["plan_request_id"]
            submitted.update(payload, id=EXIT_BROKER_ID, status="filled", filled_qty=EXIT_SHARES,
                             filled_avg_price="710", filled_at=CLOCK["timestamp"])
            if crash:
                raise SystemExit(73)
            return response(submitted)
        if submitted:
            assert request.full_url == f"{PAPER}/v2/positions"
            return response([POSITION])
        return checks()

    paper_cli.side_effect = broker
    if crash:
        with pytest.raises(SystemExit, match="73"):
            main()
        paper_cli.reset_mock(side_effect=True)
        paper_cli.side_effect = [response(ACCOUNT), response(submitted), response([POSITION])]

    assert main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "reconciled"
    assert result["broker_order_id"] == EXIT_BROKER_ID
    assert result["client_order_id"] == submitted["client_order_id"] != bought["client_order_id"]
    assert result["filled_shares"] == EXIT_SHARES
    assert result["remaining_shares"] == "0"
    if crash:
        assert requested_urls(paper_cli) == [
            f"{PAPER}/v2/account", f"{PAPER}/v2/orders:by_client_order_id?client_order_id={submitted['client_order_id']}",
            f"{PAPER}/v2/positions",
        ]
        assert all(call.args[0].get_method() == "GET" for call in paper_cli.call_args_list)

    paper_cli.reset_mock()
    assert main() == 0
    assert json.loads(capsys.readouterr().out) == result
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-buy", SESSION, "SPY"])
    assert main() == 0
    assert json.loads(capsys.readouterr().out) == bought
    paper_cli.assert_not_called()
    assert {saved["client_order_id"]: saved for saved, in read_intents(paper_db)} == {
        bought["client_order_id"]: bought, result["client_order_id"]: result,
    }

    if crash:
        # Emulate restoring a journal snapshot from before the sell.
        with psycopg.connect(paper_db) as connection:
            connection.execute("DELETE FROM stocker_rebuild.open_intents WHERE kind = 'paper_exit'")
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-sell", "2026-11-30", "SPY"])
        paper_cli.side_effect = [response(TRADING_ACCOUNT), response(submitted)]
        assert main() == 1
        assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_SELL_ALREADY_AT_BROKER"
        assert requested_urls(paper_cli) == [
            f"{PAPER}/v2/account", f"{PAPER}/v2/orders:by_client_order_id?client_order_id={submitted['client_order_id']}",
        ]
        assert read_intents(paper_db) == [(bought,)]


def test_paper_sell_does_not_close_with_a_partial_fill_or_nonzero_position(paper_db, paper_cli, monkeypatch, capsys):
    seed_paper_exit(paper_cli, monkeypatch, capsys)
    checks = Mock(side_effect=sell_preflight())
    broker_order = {}

    def broker(request, *, timeout):
        if request.get_method() == "POST":
            broker_order.update(json.loads(request.data), id=EXIT_BROKER_ID, status="partially_filled",
                                filled_qty="0.07", filled_avg_price="710")
            return response(broker_order)
        return checks()

    paper_cli.side_effect = broker
    assert main() == 1
    partial = json.loads(capsys.readouterr().out)
    assert (partial["status"], partial["filled_shares"], partial["broker_status"]) == (
        "unknown", "0.07", "partially_filled",
    )
    assert "remaining_shares" not in partial

    paper_cli.reset_mock(side_effect=True)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-sell", SESSION, "SPY",
                                      "--resume-after", partial["client_order_id"]])
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_SELL_REMAINDER_UNCONFIRMED"
    paper_cli.assert_not_called()
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-sell", SESSION, "SPY"])

    paper_cli.side_effect = [response(ACCOUNT), response({**broker_order, "qty": "0.2"})]
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_ORDER_EVIDENCE_MISMATCH"
    assert (partial,) in read_intents(paper_db)

    completed = {**broker_order, "status": "filled", "filled_qty": EXIT_SHARES, "filled_at": CLOCK["timestamp"]}
    paper_cli.side_effect = [response(ACCOUNT), response(completed), response([{**EXIT_POSITION, "qty": "0.07"}])]
    assert main() == 1
    pending = json.loads(capsys.readouterr().out)
    assert (pending["status"], pending["reason"], pending["remaining_shares"]) == (
        "unknown", "PAPER_POSITION_STILL_OPEN", "0.07",
    )
    assert (pending,) in read_intents(paper_db)

    paper_cli.side_effect = [response(ACCOUNT), response(completed), response([POSITION])]
    assert main() == 0
    settled = json.loads(capsys.readouterr().out)
    assert (settled["status"], settled["remaining_shares"]) == ("reconciled", "0")
    assert all(call.args[0].get_method() == "GET" for call in paper_cli.call_args_list)


def test_paper_sell_blocks_a_position_that_differs_from_the_buy(paper_db, paper_cli, monkeypatch, capsys):
    bought = seed_paper_exit(paper_cli, monkeypatch, capsys)
    paper_cli.side_effect = sell_preflight({**EXIT_POSITION, "qty": "0.3"})

    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_POSITION_DIFFERS_FROM_BUY"
    assert read_intents(paper_db) == [(bought,)]
    assert all(call.args[0].get_method() == "GET" for call in paper_cli.call_args_list)


NEXT_SESSION = "2026-11-30"
NEXT_CLOCK = {"timestamp": "2026-11-30T09:31:00-05:00", "is_open": True,
              "next_close": "2026-11-30T16:00:00-05:00"}


def test_paper_sell_retries_a_provably_unsent_intent_next_session(paper_db, paper_cli, monkeypatch, capsys):
    bought = seed_paper_exit(paper_cli, monkeypatch, capsys)
    paper_cli.side_effect = sell_preflight()
    monkeypatch.setattr(paper_sell, "past_deadline", Mock(side_effect=[False, True]))

    assert main() == 1
    unsent = json.loads(capsys.readouterr().out)
    assert (unsent["status"], unsent["reason"]) == ("blocked", "PAPER_MARKET_WINDOW_ELAPSED")
    assert (unsent,) in read_intents(paper_db)
    assert all(call.args[0].get_method() == "GET" for call in paper_cli.call_args_list)

    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-sell", NEXT_SESSION, "SPY"])
    monkeypatch.setattr(paper_sell, "past_deadline", Mock(return_value=False))
    checks = Mock(side_effect=sell_preflight(clock=NEXT_CLOCK))
    accepted = {}

    def broker(request, *, timeout):
        if request.get_method() == "POST":
            assert not accepted
            order = json.loads(request.data)
            assert order["client_order_id"] == unsent["client_order_id"]
            assert order["qty"] == EXIT_SHARES
            pending = next(saved for saved, in read_intents(paper_db)
                           if saved["client_order_id"] == order["client_order_id"])
            assert (pending["status"], pending["target_session"]) == ("unknown", NEXT_SESSION)
            accepted.update(order, id=EXIT_BROKER_ID, status="filled", filled_qty=EXIT_SHARES,
                            filled_avg_price="710", filled_at=NEXT_CLOCK["timestamp"])
            return response(accepted)
        return response([POSITION]) if accepted else checks()

    paper_cli.side_effect = broker
    assert main() == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["status"], result["remaining_shares"]) == ("reconciled", "0")
    assert len(read_intents(paper_db)) == 2
    assert (bought,) in read_intents(paper_db)


def save_held_plan(dsn, tmp_path, monkeypatch, capsys, *, shares="4.5", next_session=False, no_trade=False):
    fixture = Path(__file__).with_name("fixtures") / "held-session.json"
    snapshot = json.loads(fixture.read_text())
    closes, positions = snapshot["snapshot"]["closes"], snapshot["prior"]["positions"]
    closes["SPY"] = closes.pop("ALPHA")
    positions["SPY"] = {**positions.pop("ALPHA"), "shares": shares}
    if next_session:
        snapshot["snapshot"]["session"] = SESSION
        snapshot["prior"]["session"] = "2026-11-25"
    if no_trade:
        closes["SPY"]["signal"] = "8"
        positions["SPY"]["sessions_held"] = 20
    path = tmp_path / "paper-held-session.json"
    path.write_text(json.dumps(snapshot))
    with monkeypatch.context() as settings:
        settings.setenv("STOCKER_PLANNING_DSN", dsn)
        settings.setattr(sys, "argv", ["stocker_batch", "plan-close", str(path)])
        assert main() == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def paper_coordinator(paper_db, monkeypatch):
    monkeypatch.setenv("STOCKER_PAPER_COORDINATOR_DSN", paper_db)
    return paper_db


def approve_held_plan(saved, monkeypatch, capsys, *, code=0):
    with monkeypatch.context() as settings:
        settings.setattr(sys, "argv", ["stocker_batch", "paper-approve", saved["plan"]["target_session"], saved["request_id"]])
        assert main() == code
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("case", ["insufficient_cash", "partial", "lost_response"])
def test_paper_open_runs_one_approved_fractional_buy(paper_db, paper_coordinator, paper_cli, tmp_path, monkeypatch,
                                                     capsys, case):
    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys, no_trade=True)
    saved["plan"]["buys"] = {"SPY": "125.25"}
    with psycopg.connect(paper_db) as connection:
        connection.execute("UPDATE stocker_rebuild.close_runs SET result = %s WHERE request_id = %s",
                           (json.dumps(saved), saved["request_id"]))
    approval = approve_held_plan(saved, monkeypatch, capsys)
    assert approval["buys"] == {"SPY": "125.25"}
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", SESSION, approval["plan_approval_id"]])

    account = {**TRADING_ACCOUNT, "cash": "125.24"} if case == "insufficient_cash" else TRADING_ACCOUNT
    checks = Mock(side_effect=[response(account), order_not_found(), response(CLOCK), response(ASSET), response([]), response([])])
    accepted = {}

    def broker(request, *, timeout):
        if request.get_method() != "POST":
            return checks()
        assert not accepted
        order = json.loads(request.data)
        assert (order["side"], order["symbol"], order["notional"]) == ("buy", "SPY", "125.25")
        with psycopg.connect(paper_coordinator) as connection:
            assert connection.execute("SELECT approval_id FROM stocker_rebuild.paper_submission_claims").fetchall() == [
                (approval["plan_approval_id"],),
            ]
        accepted.update(order, id=ORDER["id"], filled_avg_price="501.00", filled_at=CLOCK["timestamp"])
        if case == "partial":
            accepted.update(status="canceled", filled_qty="0.1", filled_at=None)
            return response(accepted)
        accepted.update(status="filled", filled_qty="0.25")
        raise SystemExit(74)

    paper_cli.side_effect = broker
    if case == "lost_response":
        with pytest.raises(SystemExit, match="74"):
            main()
        assert sum(call.args[0].get_method() == "POST" for call in paper_cli.call_args_list) == 1
        assert read_intents(paper_db)[0][0]["status"] == "unknown"
        paper_cli.reset_mock(side_effect=True)
        paper_cli.side_effect = [response(account), response(accepted)]
        assert main() == 0
        result = json.loads(capsys.readouterr().out)
        assert (result["status"], result["client_order_id"], result["filled_shares"]) == (
            "reconciled", accepted["client_order_id"], "0.25",
        )
        assert all(call.args[0].get_method() == "GET" for call in paper_cli.call_args_list)
    else:
        assert main() == 1
        result = json.loads(capsys.readouterr().out)
        if case == "insufficient_cash":
            assert result["reason"] == "INSUFFICIENT_CASH"
            assert read_intents(paper_db) == []
            assert not accepted
            return
        assert (result["status"], result["filled_shares"]) == ("partial", "0.1")

    assert read_intents(paper_db) == [(result,)]
    paper_cli.reset_mock(side_effect=True)
    paper_cli.side_effect = AssertionError("A settled PAPER buy reread the broker")
    assert main() == int(case == "partial")
    assert json.loads(capsys.readouterr().out) == result
    paper_cli.assert_not_called()


@pytest.mark.parametrize(("cash_short", "resume_sale"), [
    pytest.param(False, False, id="restart-during-final-buy"),
    pytest.param(True, False, id="stale-broker-cash"),
    pytest.param(False, True, id="confirmed-sell-remainder"),
])
def test_paper_open_orders_a_batch_and_reserves_previous_buy_cost(paper_db, paper_coordinator, paper_cli, tmp_path,
                                                             monkeypatch, capsys, cash_short, resume_sale):
    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    saved["plan"]["exits"] = {"SPY": "0.5", "QQQ": "0.5"}
    saved["plan"]["buys"] = {"IWM": "50", "DIA": "60"}
    with psycopg.connect(paper_db) as connection:
        connection.execute("UPDATE stocker_rebuild.close_runs SET result = %s WHERE request_id = %s",
                           (json.dumps(saved), saved["request_id"]))
    approval = approve_held_plan(saved, monkeypatch, capsys)
    opening = ["stocker_batch", "paper-open", SESSION, approval["plan_approval_id"]]
    monkeypatch.setattr(sys, "argv", opening)

    positions = {"SPY": "0.5", "QQQ": "0.5"}
    submitted = {}
    order_ids = iter(("f8bfca86-29bf-4ce8-9731-9dd1f4da5264", "e4a2896d-d7c0-4102-94e6-48c5c11b84b0",
                      OTHER_ID, EXIT_BROKER_ID, ORDER["id"]))
    sequence = []

    def broker(request, *, timeout):
        path = urlsplit(request.full_url)
        if request.get_method() == "POST":
            order = json.loads(request.data)
            order_id, symbol = order["client_order_id"], order["symbol"]
            assert order_id not in submitted, "A batch leg was submitted twice"
            sequence.append((order["side"], symbol))
            if order["side"] == "sell":
                quantity = positions.pop(symbol)
                assert order["qty"] == quantity
                if resume_sale and symbol == "QQQ" and quantity == "0.5":
                    positions[symbol] = "0.3"
                    submitted[order_id] = {**order, "id": next(order_ids), "status": "canceled", "filled_qty": "0.2",
                                           "filled_avg_price": "100", "filled_at": None}
                    return response(submitted[order_id])
            else:
                quantity = {"DIA": "0.6", "IWM": "0.5"}[symbol]
                positions[symbol] = quantity
            submitted[order_id] = {**order, "id": next(order_ids), "status": "filled", "filled_qty": quantity,
                                   "filled_avg_price": "100", "filled_at": CLOCK["timestamp"]}
            if symbol == "IWM":
                raise SystemExit(74)
            return response(submitted[order_id])
        if path.path == "/v2/orders:by_client_order_id":
            found = submitted.get(parse_qs(path.query)["client_order_id"][0])
            if found is None:
                raise order_not_found()
            return response(found)
        if path.path == "/v2/account":
            return response({**TRADING_ACCOUNT, "cash": "100" if cash_short else "150"})
        if path.path == "/v2/positions":
            return response([{"symbol": symbol, "qty": qty, "side": "long"} for symbol, qty in positions.items()])
        if path.path == "/v2/clock":
            return response(CLOCK)
        if path.path.startswith("/v2/assets/"):
            return response({**ASSET, "symbol": path.path.rsplit("/", 1)[-1]})
        assert path.path == "/v2/orders"
        return response([])

    paper_cli.side_effect = broker
    expected = [("sell", "QQQ"), ("sell", "SPY"), ("buy", "DIA")]
    if resume_sale:
        assert main() == 1
        partial = json.loads(capsys.readouterr().out)
        assert partial["status"] == "partial" and partial["remaining_shares"] == "0.3"
        assert sequence == expected[:1]
        expected.insert(0, ("sell", "QQQ"))
        resume = [*opening, "--resume-after", partial["client_order_id"]]
        monkeypatch.setattr(sys, "argv", resume)
        conflict = dispute_held_plan(paper_db, tmp_path, monkeypatch, capsys)
        paper_cli.reset_mock()
        assert main() == 1 and json.loads(capsys.readouterr().out)["reason"] == "PLAN_DISPUTED"
        paper_cli.assert_not_called()
        assert sequence == [("sell", "QQQ")] and len(read_intents(paper_db)) == 1
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "review-plan", "--paper", saved["request_id"],
                                         conflict["request_id"], "confirm-original", "--evidence", "reviewed-exit"])
        assert main() == 0
        capsys.readouterr()
        monkeypatch.setattr(sys, "argv", resume)
    if cash_short:
        assert main() == 1
        result = json.loads(capsys.readouterr().out)
        assert result["reason"] == "INSUFFICIENT_CASH"
        assert sequence == expected
    else:
        with pytest.raises(SystemExit, match="74"):
            main()
        expected.append(("buy", "IWM"))
        assert sequence == expected and len(read_intents(paper_db)) == len(expected)
        paper_cli.reset_mock()
        monkeypatch.setattr(sys, "argv", opening)
        assert main() == 0
        result = json.loads(capsys.readouterr().out)
        assert result["status"] == "reconciled"
        assert [order["security_id"] for order in result["orders"]] == ["QQQ", "SPY", "DIA", "IWM"]
        assert [call.args[0].get_method() for call in paper_cli.call_args_list] == ["GET", "GET"]

    assert sequence == expected and len(submitted) == len(expected)
    paper_cli.reset_mock()
    assert main() == int(cash_short)
    assert json.loads(capsys.readouterr().out) == result
    paper_cli.assert_not_called()


@pytest.mark.parametrize("crash", [False, True], ids=["full-exit", "crash-recovery"])
def test_paper_open_executes_the_committed_plan_once(paper_db, paper_coordinator, make_paper_db, paper_cli,
                                                     tmp_path, monkeypatch, capsys, crash):
    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    plan_id = saved["request_id"]
    assert saved["plan"]["exits"] == {"SPY": "4.5"}
    approval_id = approve_held_plan(saved, monkeypatch, capsys)["plan_approval_id"]
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", SESSION, approval_id])
    checks = Mock(side_effect=sell_preflight({**EXIT_POSITION, "qty": "4.5"}))
    accepted = {}

    def broker(request, *, timeout):
        if request.get_method() == "POST":
            assert not accepted, "The committed plan submitted twice"
            order = json.loads(request.data)
            assert order == {"client_order_id": order["client_order_id"], "type": "market", "time_in_force": "day",
                             "symbol": "SPY", "side": "sell", "qty": "4.5"}
            ((pending,),) = read_intents(paper_db)
            assert (pending["client_order_id"], pending["plan_request_id"], pending["status"]) == (
                order["client_order_id"], plan_id, "unknown",
            )
            with psycopg.connect(paper_db) as connection:
                account_id, = connection.execute("SELECT account_id FROM stocker_rebuild.paper_account").fetchone()
                assert str(account_id) == EXPECTED_ID
            with psycopg.connect(paper_coordinator) as connection:
                assert connection.execute("""
                    SELECT approval_id FROM stocker_rebuild.paper_submission_claims WHERE client_order_id = %s
                """, (order["client_order_id"],)).fetchone() == (approval_id,)
            accepted.update(order, id=EXIT_BROKER_ID, status="filled", filled_qty="4.5",
                            filled_avg_price="710", filled_at=CLOCK["timestamp"])
            if crash:
                raise SystemExit(74)
            return response(accepted)
        if accepted:
            assert request.full_url == f"{PAPER}/v2/positions"
            return response([POSITION])
        return checks()

    paper_cli.side_effect = broker
    if crash:
        with pytest.raises(SystemExit, match="74"):
            main()
        paper_cli.reset_mock(side_effect=True)

        later = save_held_plan(paper_db, tmp_path, monkeypatch, capsys, next_session=True)
        assert later["plan"]["target_session"] == NEXT_SESSION
        later_approval = approve_held_plan(later, monkeypatch, capsys)["plan_approval_id"]
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", NEXT_SESSION, later_approval])
        assert main() == 1
        assert json.loads(capsys.readouterr().out)["reason"] == "OUTSTANDING_ORDER_UNKNOWN"
        paper_cli.assert_not_called()

        monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", SESSION, approval_id])
        paper_cli.side_effect = [response(ACCOUNT), response(accepted), response([POSITION])]

    assert main() == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["status"], result["remaining_shares"], result["plan_request_id"]) == ("reconciled", "0", plan_id)
    assert (result["broker_order_id"], result["client_order_id"]) == (EXIT_BROKER_ID, accepted["client_order_id"])
    assert read_intents(paper_db) == [(result,)]
    if crash:
        assert requested_urls(paper_cli) == [
            f"{PAPER}/v2/account", f"{PAPER}/v2/orders:by_client_order_id?client_order_id={accepted['client_order_id']}",
            f"{PAPER}/v2/positions",
        ]
        assert all(call.args[0].get_method() == "GET" for call in paper_cli.call_args_list)

    paper_cli.reset_mock()
    assert main() == 0
    assert json.loads(capsys.readouterr().out) == result
    paper_cli.assert_not_called()

    if crash:
        different = save_held_plan(make_paper_db(), tmp_path, monkeypatch, capsys, shares="4")
        assert different["request_id"] != plan_id
        assert approve_held_plan(different, monkeypatch, capsys, code=1)["reason"] == "PAPER_APPROVAL_CONFLICT"
        paper_cli.assert_not_called()


def test_paper_open_checks_both_plan_dates_and_requires_a_committed_plan(paper_db, paper_coordinator, paper_cli,
                                                                       tmp_path, monkeypatch, capsys):
    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    plan_id = saved["request_id"]
    approved_id = approve_held_plan(saved, monkeypatch, capsys)["plan_approval_id"]
    for day, approved, reason in [
        (SESSION, plan_id, "PAPER_APPROVAL_ID_INVALID"),
        (SESSION, "a" * 64 + "." + "b" * 64, "NO_SAVED_PLAN"),
        (NEXT_SESSION, approved_id, "PLAN_SESSION_MISMATCH"),
    ]:
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", day, approved])
        assert main() == 1
        assert json.loads(capsys.readouterr().out)["reason"] == reason

    with psycopg.connect(paper_db) as connection:
        connection.execute("""
            UPDATE stocker_rebuild.close_runs SET result = jsonb_set(result, '{plan,target_session}', to_jsonb(%s::text))
            WHERE request_id = %s
        """, (NEXT_SESSION, plan_id))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", SESSION, approved_id])
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PLAN_SESSION_MISMATCH"
    paper_cli.assert_not_called()
    assert read_intents(paper_db) == []


def test_paper_open_records_no_trade_after_verifying_the_account(paper_db, paper_coordinator, paper_cli,
                                                                  tmp_path, monkeypatch, capsys):
    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys, no_trade=True)
    approved_id = approve_held_plan(saved, monkeypatch, capsys)["plan_approval_id"]
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", SESSION, approved_id])
    paper_cli.side_effect = [response({**ACCOUNT, "id": OTHER_ID}), response(ACCOUNT)]
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_ACCOUNT_MISMATCH"
    with psycopg.connect(paper_db) as connection:
        assert connection.execute("SELECT * FROM stocker_rebuild.paper_account").fetchall() == []
        assert connection.execute("SELECT * FROM stocker_rebuild.open_preflight").fetchall() == []
    assert main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {
        "status": "no_trade", "target_session": SESSION, "plan_request_id": saved["request_id"],
        "plan_approval_id": approved_id,
    }
    assert main() == 0
    assert json.loads(capsys.readouterr().out) == result
    assert requested_urls(paper_cli) == [f"{PAPER}/v2/account"] * 2
    with psycopg.connect(paper_db) as connection:
        assert connection.execute("SELECT account_id::text FROM stocker_rebuild.paper_account").fetchall() == [(EXPECTED_ID,)]
        assert connection.execute("""
            SELECT target_session::text, plan_request_id, result FROM stocker_rebuild.open_preflight
        """).fetchall() == [(SESSION, saved["request_id"], {**result, "paper_account_id": EXPECTED_ID})]
    assert read_intents(paper_db) == []


@pytest.mark.parametrize("no_trade", [False, True])
def test_paper_open_cannot_take_over_a_simulator_journal(disposable_database, paper_coordinator, paper_cli,
                                                        tmp_path, monkeypatch, capsys, no_trade):
    monkeypatch.setenv("STOCKER_PAPER_DSN", disposable_database)
    with monkeypatch.context() as settings:
        settings.setenv("STOCKER_PLANNING_DSN", disposable_database)
        settings.setattr(sys, "argv", ["stocker_batch", "init-db"])
        assert main() == 0
        settings.setattr(sys, "argv", ["stocker_batch", "simulate-open", SESSION])
        assert main() == 1
        assert json.loads(capsys.readouterr().out)["reason"] == "NO_SAVED_PLAN"
    saved = save_held_plan(disposable_database, tmp_path, monkeypatch, capsys, no_trade=no_trade)
    assert approve_held_plan(saved, monkeypatch, capsys, code=1)["reason"] == "PAPER_JOURNAL_ALREADY_IN_USE"
    paper_cli.assert_not_called()
    assert read_intents(disposable_database) == []


def test_paper_open_rejects_a_changed_exit_after_approval(paper_db, paper_coordinator, paper_cli,
                                                        tmp_path, monkeypatch, capsys):
    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    approved = approve_held_plan(saved, monkeypatch, capsys)
    assert approved["exits"] == {"SPY": "4.5"}
    assert approve_held_plan(saved, monkeypatch, capsys) == approved
    with psycopg.connect(paper_db) as connection:
        connection.execute("""
            UPDATE stocker_rebuild.close_runs SET result = jsonb_set(result, '{plan,exits}', '{"BRAVO":"7.5"}')
            WHERE request_id = %s
        """, (saved["request_id"],))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", SESSION, approved["plan_approval_id"]])
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_PLAN_APPROVAL_MISMATCH"
    assert approve_held_plan(saved, monkeypatch, capsys, code=1)["reason"] == "PAPER_APPROVAL_CONFLICT"
    paper_cli.assert_not_called()
    assert read_intents(paper_db) == []


def test_two_paper_journals_can_only_submit_once(paper_db, paper_coordinator, make_paper_db, paper_cli,
                                               tmp_path, monkeypatch, capsys):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import date
    from threading import Barrier, Lock, local

    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    approved = approve_held_plan(saved, monkeypatch, capsys)
    approval_id = approved["plan_approval_id"]
    other_journal = make_paper_db()
    assert save_held_plan(other_journal, tmp_path, monkeypatch, capsys) == saved
    session = date.fromisoformat(SESSION)
    result = paper_open.run_paper_open(other_journal, other_journal, session, approval_id)
    assert result["reason"] == "PAPER_APPROVAL_NOT_FOUND"
    with monkeypatch.context() as other_account:
        other_account.setenv("STOCKER_ALPACA_PAPER_ACCOUNT_ID", OTHER_ID)
        result = paper_open.run_paper_open(other_journal, paper_coordinator, session, approval_id)
        assert result["reason"] == "PAPER_PLAN_APPROVAL_MISMATCH"
    paper_cli.assert_not_called()

    positions_read = Barrier(2, timeout=8)
    worker = local()
    guard = Lock()
    accepted = {}

    def broker(request, *, timeout):
        url = urlsplit(request.full_url)
        if request.get_method() == "POST":
            assert url.path == "/v2/orders"
            order = json.loads(request.data)
            with guard:
                assert not accepted, "Both journals sent a POST"
                accepted.update(order, id=EXIT_BROKER_ID, status="filled", filled_qty="4.5",
                                filled_avg_price="710", filled_at=CLOCK["timestamp"])
                worker.submitted = True
                return response(accepted)
        if url.path == "/v2/account":
            return response(TRADING_ACCOUNT)
        if url.path == "/v2/orders:by_client_order_id":
            raise order_not_found()
        if url.path == "/v2/clock":
            return response(CLOCK)
        if url.path == "/v2/assets/SPY":
            return response(ASSET)
        if url.path == "/v2/orders":
            return response([])
        if url.path == "/v2/positions":
            if getattr(worker, "submitted", False):
                return response([])
            positions_read.wait()
            return response([{**EXIT_POSITION, "qty": "4.5"}])
        pytest.fail(f"Unexpected broker request to {url.path}")

    paper_cli.side_effect = broker
    with ThreadPoolExecutor(max_workers=2) as workers:
        journals = (paper_db, other_journal)
        runs = [workers.submit(paper_open.run_paper_open, dsn, paper_coordinator, session, approval_id) for dsn in journals]
        results = [run.result(timeout=12) for run in runs]
    assert sorted(result["status"] for result in results) == ["reconciled", "unknown"]
    losing_journal, loser = next((dsn, result) for dsn, result in zip(journals, results) if result["status"] == "unknown")
    assert loser["reason"] == "PAPER_SUBMISSION_ALREADY_CLAIMED"
    assert loser["client_order_id"] == accepted["client_order_id"]
    assert len([call for call in paper_cli.call_args_list if call.args[0].get_method() == "POST"]) == 1

    paper_cli.reset_mock(side_effect=True)
    paper_cli.side_effect = [response(ACCOUNT), response(accepted), response([])]
    recovered = paper_open.run_paper_open(losing_journal, paper_coordinator, session, approval_id)
    assert recovered["status"] == "reconciled" and recovered["broker_order_id"] == accepted["id"]
    assert [call.args[0].get_method() for call in paper_cli.call_args_list] == ["GET", "GET", "GET"]


def test_paper_open_releases_only_a_proven_unsent_claim(paper_db, paper_coordinator, paper_cli,
                                                     tmp_path, monkeypatch, capsys):
    from psycopg.types.json import Jsonb

    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    approval_id = approve_held_plan(saved, monkeypatch, capsys)["plan_approval_id"]
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", SESSION, approval_id])
    monkeypatch.setattr(paper_sell, "past_deadline", Mock(side_effect=[False, False, True]))
    paper_cli.side_effect = sell_preflight({**EXIT_POSITION, "qty": "4.5"})
    assert main() == 1
    unsent = json.loads(capsys.readouterr().out)
    assert unsent["reason"] == "PAPER_MARKET_WINDOW_ELAPSED"
    assert all(call.args[0].get_method() == "GET" for call in paper_cli.call_args_list)
    with psycopg.connect(paper_coordinator) as connection:
        assert connection.execute("SELECT count(*) FROM stocker_rebuild.paper_submission_claims").fetchone() == (0,)
        connection.execute("UPDATE stocker_rebuild.open_intents SET result = %s", (Jsonb({**unsent, "shares": "7.5"}),))
    paper_cli.reset_mock(side_effect=True)
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_APPROVED_INTENT_MISMATCH"
    paper_cli.assert_not_called()

    with psycopg.connect(paper_coordinator) as connection:
        connection.execute("UPDATE stocker_rebuild.open_intents SET result = %s", (Jsonb(unsent),))
    monkeypatch.setattr(paper_sell, "past_deadline", Mock(return_value=False))
    order = {"id": EXIT_BROKER_ID, "symbol": "SPY", "side": "sell", "client_order_id": unsent["client_order_id"],
             "qty": "4.5", "status": "filled", "type": "market", "time_in_force": "day", "filled_qty": "4.5",
             "filled_avg_price": "710", "filled_at": CLOCK["timestamp"]}
    paper_cli.side_effect = [*sell_preflight({**EXIT_POSITION, "qty": "4.5"}), response(order), response([])]
    assert main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "reconciled"
    assert len([call for call in paper_cli.call_args_list if call.args[0].get_method() == "POST"]) == 1
    with psycopg.connect(paper_coordinator) as connection:
        assert connection.execute("SELECT count(*) FROM stocker_rebuild.paper_submission_claims").fetchone() == (1,)


@pytest.mark.parametrize("successor_fills", [True, False], ids=["full-exit", "repeated-cancellation"])
def test_paper_sell_continuation_only_sells_verified_remainder(paper_db, paper_cli, monkeypatch, capsys, successor_fills):
    bought = seed_paper_exit(paper_cli, monkeypatch, capsys)
    checks = Mock(side_effect=sell_preflight())
    remainder = {**EXIT_POSITION, "qty": "0.070891311"}
    canceled_order = {}

    def cancel_partial(request, *, timeout):
        if request.get_method() == "POST":
            assert not canceled_order
            canceled_order.update(json.loads(request.data), id=EXIT_BROKER_ID, status="canceled",
                                  filled_qty="0.07", filled_avg_price="710")
            return response(canceled_order)
        return response([remainder, POSITION]) if canceled_order else checks()

    paper_cli.side_effect = cancel_partial
    assert main() == 1
    original = json.loads(capsys.readouterr().out)
    original_id = original["client_order_id"]
    assert (original["status"], original["remaining_shares"]) == ("partial", remainder["qty"])

    if successor_fills:
        with psycopg.connect(paper_db) as connection:
            connection.execute("ALTER TABLE stocker_rebuild.open_intents DROP COLUMN previous_order_id")
            connection.execute("""
                CREATE UNIQUE INDEX open_intents_plan_kind ON stocker_rebuild.open_intents (plan_request_id, kind)
            """)
            connection.execute("""
                UPDATE stocker_rebuild.open_intents SET result = result - 'remaining_shares' WHERE client_order_id = %s
            """, (original_id,))
        del original["remaining_shares"]
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "init-paper-db"])
        assert main() == 0
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-sell", SESSION, "SPY"])

    paper_cli.reset_mock(side_effect=True)
    assert main() == 1
    assert json.loads(capsys.readouterr().out) == original
    paper_cli.assert_not_called()

    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-sell", NEXT_SESSION, "SPY", "--resume-after", original_id])
    paper_cli.side_effect = sell_preflight({**remainder, "qty": "0.1"}, clock=NEXT_CLOCK)
    assert main() == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "PAPER_POSITION_DIFFERS_FROM_REMAINDER"
    assert len(read_intents(paper_db)) == 2
    assert all(call.args[0].get_method() == "GET" for call in paper_cli.call_args_list)

    successor = {}
    checks = Mock(side_effect=sell_preflight(remainder, clock=NEXT_CLOCK))
    next_positions = [POSITION] if successor_fills else [POSITION, {**remainder, "qty": "0.060891311"}]

    def interrupted_submit(request, *, timeout):
        if request.get_method() == "POST":
            assert not successor
            order = json.loads(request.data)
            assert order["qty"] == remainder["qty"] and order["client_order_id"] != original_id
            with psycopg.connect(paper_db) as connection:
                prior, = connection.execute("""
                    SELECT previous_order_id FROM stocker_rebuild.open_intents WHERE client_order_id = %s
                """, (order["client_order_id"],)).fetchone()
                assert prior == original_id
            successor.update(order, id=OTHER_ID, status="filled" if successor_fills else "canceled",
                             filled_qty=remainder["qty"] if successor_fills else "0.01", filled_avg_price="710",
                             filled_at=NEXT_CLOCK["timestamp"] if successor_fills else None)
            raise SystemExit(73)
        return checks()

    paper_cli.side_effect = interrupted_submit
    with pytest.raises(SystemExit, match="73"):
        main()
    paper_cli.reset_mock(side_effect=True)
    paper_cli.side_effect = [response(ACCOUNT), response(successor), response(next_positions)]

    assert main() == int(not successor_fills)
    recovered = json.loads(capsys.readouterr().out)
    assert (recovered["status"], recovered["remaining_shares"]) == (
        ("reconciled", "0") if successor_fills else ("partial", "0.060891311")
    )
    assert recovered["client_order_id"] == successor["client_order_id"]
    assert requested_urls(paper_cli) == [
        f"{PAPER}/v2/account", f"{PAPER}/v2/orders:by_client_order_id?client_order_id={successor['client_order_id']}",
        f"{PAPER}/v2/positions",
    ]
    assert all(call.args[0].get_method() == "GET" for call in paper_cli.call_args_list)
    paper_cli.reset_mock()
    assert main() == int(not successor_fills)
    assert json.loads(capsys.readouterr().out) == recovered
    paper_cli.assert_not_called()
    assert {saved["client_order_id"]: saved for saved, in read_intents(paper_db)} == {
        bought["client_order_id"]: bought, original_id: original, recovered["client_order_id"]: recovered,
    }

    # A snapshot taken before the successor was journaled still finds it at Alpaca.
    with psycopg.connect(paper_db) as connection:
        connection.execute("DELETE FROM stocker_rebuild.open_intents WHERE previous_order_id = %s", (original_id,))
    paper_cli.side_effect = [response(TRADING_ACCOUNT), response(successor)]
    assert main() == 1
    found = json.loads(capsys.readouterr().out)
    assert (found["reason"], found["client_order_id"]) == ("PAPER_SELL_ALREADY_AT_BROKER", successor["client_order_id"])
    assert [call.args[0].get_method() for call in paper_cli.call_args_list] == ["GET", "GET"]
    assert len(read_intents(paper_db)) == 2


def dispute_held_plan(dsn, tmp_path, monkeypatch, capsys):
    path = tmp_path / "paper-held-session.json"
    alternate = json.loads(path.read_bytes())
    alternate["snapshot"]["closes"]["SPY"]["signal"] = "8"
    alternate["prior"]["positions"]["SPY"]["sessions_held"] = 20
    path.write_text(json.dumps(alternate))
    with monkeypatch.context() as settings:
        settings.setenv("STOCKER_PLANNING_DSN", dsn)
        settings.setattr(sys, "argv", ["stocker_batch", "plan-close", str(path)])
        assert main() == 1
    return json.loads(capsys.readouterr().out)


def test_dispute_stops_approved_exit_in_both_journals(paper_db, paper_coordinator, make_paper_db,
                                                      paper_cli, tmp_path, monkeypatch, capsys):
    from datetime import date

    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    approval = approve_held_plan(saved, monkeypatch, capsys)["plan_approval_id"]
    other = make_paper_db()
    assert save_held_plan(other, tmp_path, monkeypatch, capsys) == saved
    dispute = dispute_held_plan(other, tmp_path, monkeypatch, capsys)
    assert dispute["reason"] == "SESSION_ALREADY_PLANNED"
    paper_cli.side_effect = AssertionError("Contacted broker for a disputed sale")
    for journal in (paper_db, other):
        outcome = paper_open.run_paper_open(journal, paper_coordinator, date.fromisoformat(SESSION), approval)
        assert outcome["reason"] == "PLAN_DISPUTED"
        assert read_intents(journal) == []
    assert approve_held_plan(saved, monkeypatch, capsys, code=1)["reason"] == "PLAN_DISPUTED"
    paper_cli.assert_not_called()


@pytest.mark.parametrize("wrong_mode", [False, True], ids=["missing", "simulator"])
def test_dispute_is_held_locally_until_coordinator_recovers(paper_db, paper_coordinator, paper_cli,
                                                            tmp_path, monkeypatch, capsys, wrong_mode, disposable_database):
    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    approval = approve_held_plan(saved, monkeypatch, capsys)["plan_approval_id"]
    with monkeypatch.context() as offline:
        if wrong_mode:
            offline.setenv("STOCKER_PLANNING_DSN", disposable_database)
            offline.setattr(sys, "argv", ["stocker_batch", "init-db"])
            assert main() == 0
            offline.setenv("STOCKER_PAPER_COORDINATOR_DSN", disposable_database)
        else:
            offline.delenv("STOCKER_PAPER_COORDINATOR_DSN")
        unavailable = dispute_held_plan(paper_db, tmp_path, offline, capsys)
        assert unavailable["reason"] == "PAPER_COORDINATOR_UNAVAILABLE"
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", SESSION, approval])
    assert main() == 1 and json.loads(capsys.readouterr().out)["reason"] == "PLAN_DISPUTED"
    for _ in range(2):
        conflict = dispute_held_plan(paper_db, tmp_path, monkeypatch, capsys)
        assert (conflict["request_id"], conflict["reason"]) == (unavailable["request_id"], "SESSION_ALREADY_PLANNED")
    with psycopg.connect(paper_coordinator) as connection:
        assert connection.execute("SELECT plan_request_id FROM stocker_rebuild.plan_disputes").fetchall() == [
            (saved["request_id"],)
        ]
    assert main() == 1 and json.loads(capsys.readouterr().out)["reason"] == "PLAN_DISPUTED"
    paper_cli.assert_not_called()


@pytest.mark.parametrize("buy", [False, True])
@pytest.mark.parametrize("same_journal", [False, True])
def test_dispute_during_broker_checks_stops_dispatch(paper_db, paper_coordinator, make_paper_db,
                                                     paper_cli, tmp_path, monkeypatch, capsys, buy, same_journal):
    from psycopg.conninfo import make_conninfo

    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    if buy:
        saved["plan"].update(exits={}, buys={"SPY": "100"})
        with psycopg.connect(paper_db) as connection:
            connection.execute("UPDATE stocker_rebuild.close_runs SET result = %s WHERE request_id = %s",
                               (json.dumps(saved), saved["request_id"]))
    approval = approve_held_plan(saved, monkeypatch, capsys)["plan_approval_id"]
    if same_journal:
        other = make_conninfo(paper_db, options="-c lock_timeout=1500")
    else:
        other = make_paper_db()
        save_held_plan(other, tmp_path, monkeypatch, capsys)
    monkeypatch.setenv("STOCKER_PAPER_DSN", paper_db)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", SESSION, approval])
    responses = Mock(side_effect=new_buy_responses() if buy else sell_preflight({**EXIT_POSITION, "qty": "4.5"}))

    def interrupt(request, *, timeout):
        assert request.get_method() == "GET"
        if request.full_url.endswith("/positions"):
            conflict = dispute_held_plan(other, tmp_path, monkeypatch, capsys)
            assert conflict["reason"] == "SESSION_ALREADY_PLANNED"
        return responses()

    paper_cli.side_effect = interrupt
    assert main() == 1 and json.loads(capsys.readouterr().out)["reason"] == "PLAN_DISPUTED"
    assert read_intents(paper_db) == []
    with psycopg.connect(paper_coordinator) as connection:
        assert connection.execute("SELECT count(*) FROM stocker_rebuild.paper_submission_claims").fetchone() == (0,)


def test_upgrade_forwards_an_existing_dispute_to_shared_coordinator(paper_db, paper_coordinator, make_paper_db,
                                                                   tmp_path, monkeypatch, capsys, paper_cli):
    from stocker_batch import postgres

    shared = paper_coordinator
    journal = make_paper_db()
    saved = save_held_plan(journal, tmp_path, monkeypatch, capsys)
    with psycopg.connect(journal) as connection:
        connection.execute("DROP TABLE stocker_rebuild.plan_disputes")
        postgres.block(connection, "b" * 64, "SESSION_ALREADY_PLANNED", f"A different plan already exists for {SESSION}")
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "init-paper-db"])
    assert main() == 0
    assert approve_held_plan(saved, monkeypatch, capsys, code=1)["reason"] == "PLAN_DISPUTED"
    with psycopg.connect(shared) as connection:
        assert connection.execute("SELECT plan_request_id FROM stocker_rebuild.plan_disputes").fetchall() == [
            (saved["request_id"],)
        ]
    paper_cli.assert_not_called()


def test_competing_journal_approval_holds_the_original(paper_db, paper_coordinator, make_paper_db,
                                                       paper_cli, tmp_path, monkeypatch, capsys):
    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    approval = approve_held_plan(saved, monkeypatch, capsys)["plan_approval_id"]
    other = save_held_plan(make_paper_db(), tmp_path, monkeypatch, capsys, no_trade=True)
    assert approve_held_plan(other, monkeypatch, capsys, code=1)["reason"] == "PAPER_APPROVAL_CONFLICT"
    monkeypatch.setenv("STOCKER_PAPER_DSN", paper_db)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", SESSION, approval])
    assert main() == 1 and json.loads(capsys.readouterr().out)["reason"] == "PLAN_DISPUTED"
    paper_cli.assert_not_called()


def test_dispute_between_legs_preserves_sale_and_blocks_buy(paper_db, paper_coordinator, make_paper_db,
                                                            paper_cli, tmp_path, monkeypatch, capsys):
    from stocker_batch import disputes

    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    saved["plan"]["buys"] = {"DIA": "50"}
    with psycopg.connect(paper_db) as connection:
        connection.execute("UPDATE stocker_rebuild.close_runs SET result = %s WHERE request_id = %s",
                           (json.dumps(saved), saved["request_id"]))
    approval = approve_held_plan(saved, monkeypatch, capsys)["plan_approval_id"]
    other = make_paper_db()
    save_held_plan(other, tmp_path, monkeypatch, capsys)
    monkeypatch.setenv("STOCKER_PAPER_DSN", paper_db)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", SESSION, approval])
    checks = Mock(side_effect=[*sell_preflight({**EXIT_POSITION, "qty": "4.5"}), response([])])
    original = paper_open.execute_exit

    def broker(request, *, timeout):
        if request.get_method() == "GET":
            return checks()
        with psycopg.connect(paper_coordinator) as connection:
            assert connection.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", disputes.REVIEW_LOCK).fetchone() == (False,)
        order = json.loads(request.data)
        assert order["side"] == "sell"
        return response(dict(order, id=EXIT_BROKER_ID, status="filled", filled_qty="4.5",
                             filled_avg_price="710", filled_at=CLOCK["timestamp"]))

    def after_exit(*args, **kwargs):
        result = original(*args, **kwargs)
        assert result["status"] == "reconciled"
        assert dispute_held_plan(other, tmp_path, monkeypatch, capsys)["reason"] == "SESSION_ALREADY_PLANNED"
        return result

    paper_cli.side_effect = broker
    monkeypatch.setattr(paper_open, "execute_exit", after_exit)
    assert main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["reason"] == "PLAN_DISPUTED"
    assert [leg["status"] for leg in result["orders"]] == ["reconciled", "blocked"]
    assert read_intents(paper_db) == [(result["orders"][0],)]
    assert sum(call.args[0].get_method() == "POST" for call in paper_cli.call_args_list) == 1
    monkeypatch.setattr(paper_open, "execute_exit", original)
    paper_cli.reset_mock()
    assert main() == 1 and json.loads(capsys.readouterr().out) == result
    paper_cli.assert_not_called()


@pytest.mark.parametrize("preapproved", [False, True])
def test_confirm_original_never_releases_a_different_journals_plan(
        paper_db, paper_coordinator, make_paper_db, paper_cli, tmp_path, monkeypatch, capsys, preapproved):
    original = save_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    other = make_paper_db()
    competing = save_held_plan(other, tmp_path, monkeypatch, capsys, shares="3")
    if preapproved:
        approval = approve_held_plan(competing, monkeypatch, capsys)["plan_approval_id"]
    disputed = dispute_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    assert disputed["reason"] == "SESSION_ALREADY_PLANNED"
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "review-plan", "--paper", original["request_id"],
                                     disputed["request_id"], "confirm-original", "--evidence", "verified-original"])
    assert main() == 0 and json.loads(capsys.readouterr().out)["status"] == "reviewed"
    paper_cli.side_effect = AssertionError("Contacted broker for the wrong plan after review")
    if preapproved:
        monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", SESSION, approval])
        assert main() == 1 and json.loads(capsys.readouterr().out)["reason"] == "PLAN_DISPUTED"
    else:
        assert approve_held_plan(competing, monkeypatch, capsys, code=1)["reason"] == "PLAN_DISPUTED"
        monkeypatch.setenv("STOCKER_PAPER_DSN", paper_db)
        assert approve_held_plan(original, monkeypatch, capsys)["status"] == "approved"
    paper_cli.assert_not_called()
    assert read_intents(other) == []


def test_coordinator_restore_cannot_forget_a_dispute_known_to_the_journal(
        paper_db, paper_coordinator, make_paper_db, paper_cli, tmp_path, monkeypatch, capsys):
    journal = make_paper_db()
    saved = save_held_plan(journal, tmp_path, monkeypatch, capsys)
    approval = approve_held_plan(saved, monkeypatch, capsys)["plan_approval_id"]
    blocked = dispute_held_plan(journal, tmp_path, monkeypatch, capsys)
    assert blocked["reason"] == "SESSION_ALREADY_PLANNED"
    # Model a coordinator snapshot taken between approval and receipt of the dispute.
    with psycopg.connect(paper_coordinator) as shared:
        shared.execute("DELETE FROM stocker_rebuild.plan_disputes")
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "paper-open", SESSION, approval])
    paper_cli.side_effect = AssertionError("Contacted broker after loss of the coordinator hold")
    assert main() == 1 and json.loads(capsys.readouterr().out)["reason"] == "PLAN_DISPUTED"
    paper_cli.assert_not_called()
    assert read_intents(journal) == []

    # Restore just the missing evidence. Re-initializing never imports a clearance.
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "init-paper-db"])
    assert main() == 0
    with psycopg.connect(paper_coordinator) as shared:
        assert shared.execute("""
            SELECT plan_request_id, conflict_request_id, decision FROM stocker_rebuild.plan_disputes
        """).fetchall() == [(saved["request_id"], blocked["request_id"], None)]
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "review-plan", "--paper", saved["request_id"],
                                     blocked["request_id"], "confirm-original", "--evidence", "checked-after-restore"])
    assert main() == 0 and json.loads(capsys.readouterr().out)["status"] == "reviewed"
    assert approve_held_plan(saved, monkeypatch, capsys)["plan_approval_id"] == approval
    paper_cli.assert_not_called()


def test_simulator_review_cannot_clear_a_paper_hold(paper_db, paper_coordinator, paper_cli, tmp_path, monkeypatch, capsys):
    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    conflict = dispute_held_plan(paper_db, tmp_path, monkeypatch, capsys)
    monkeypatch.setenv("STOCKER_PLANNING_DSN", paper_db)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "review-plan", saved["request_id"], conflict["request_id"],
                                     "confirm-original", "--evidence", "sim-only"])
    assert main() == 1 and json.loads(capsys.readouterr().out)["reason"] == "REVIEW_MODE_MISMATCH"
    assert approve_held_plan(saved, monkeypatch, capsys, code=1)["reason"] == "PLAN_DISPUTED"
    paper_cli.assert_not_called()


def test_reduction_crash_recovers_only_the_approved_sale_and_keeps_retained_shares(
        paper_db, paper_coordinator, paper_cli, tmp_path, monkeypatch, capsys):
    from dataclasses import replace
    from datetime import date
    from decimal import Decimal as D
    from stocker_batch import paper_coordination as coordination

    saved = save_held_plan(paper_db, tmp_path, monkeypatch, capsys, shares="7.2")
    client = alpaca_paper.client_from_environment()
    day = date.fromisoformat(SESSION)
    position = dict(EXIT_POSITION, qty="16")
    checks = Mock(side_effect=sell_preflight(position))
    accepted = {}

    def crash(request, *, timeout):
        if request.get_method() != "POST":
            return checks()
        assert not accepted
        order = json.loads(request.data)
        assert order["qty"] == "7.2"
        pending, = read_intents(paper_db)[0]
        assert pending["retained_shares"] == "8.8" and pending["shares"] == "7.2"
        accepted.update(order, id=EXIT_BROKER_ID, status="filled", filled_qty="7.2",
                        filled_avg_price="100", filled_at=CLOCK["timestamp"])
        raise SystemExit(74)

    paper_cli.side_effect = crash
    with psycopg.connect(paper_db, autocommit=True) as db, coordination.connect(paper_coordinator) as coord:
        approved = saved | {"retained_shares": {"SPY": "8.8"}}
        approval_id = coordination.approve(coord, approved, client.account_id, day)
        plan = paper_sell.PaperExit(saved["request_id"], "SPY", D("7.2"),
                                    paper_sell.planned_order_key(client.account_id, day),
                                    claims=coordination.SubmissionClaims(coord, approval_id),
                                    bind_account=True, retain=D("8.8"))
        def run(proposal=plan):
            return paper_sell.execute_exit(db, client, day, proposal)
        with pytest.raises(SystemExit):
            run()
        paper_cli.reset_mock(side_effect=True)
        assert run(replace(plan, retain=D(0)))["reason"] == "PAPER_APPROVED_INTENT_MISMATCH"
        paper_cli.assert_not_called()
        for qty in ("0", "8.800000001", "8.8"):
            paper_cli.side_effect = [response(ACCOUNT), response(accepted),
                                     response([dict(position, qty=qty)] if qty != "0" else [])]
            result = run()
            assert result["status"] == ("reconciled" if qty == "8.8" else "unknown")
        assert all(call.args[0].get_method() == "GET" for call in paper_cli.call_args_list)
        paper_cli.reset_mock(side_effect=True)
        assert run() == result
        paper_cli.assert_not_called()


def test_reduction_remainder_excludes_the_retained_position():
    from decimal import Decimal as D
    plan = paper_sell.PaperExit("p", "SPY", D("7.2"), "key", retain=D("8.8"))
    prior = dict(status="partial", broker_order_id=EXIT_BROKER_ID, broker_status="canceled",
                 shares="7.2", filled_shares="2.2", remaining_shares="13.8", retained_shares="8.8")
    assert paper_sell.confirmed_remainder(prior, plan) == 5
    for patch in (dict(retained_shares="0"), dict(remaining_shares="5"), dict(remaining_shares="13.7")):
        assert paper_sell.confirmed_remainder(prior | patch, plan) is None


@pytest.mark.parametrize("fault", ["asset", "balance", "changed", "ok"])
def test_rc1_preview_bound_buy_is_rehearsed_only_through_the_broker_double(
        paper_db, paper_coordinator, paper_cli, fault):
    from datetime import date
    from stocker_batch import paper_coordination, postgres, rc1_preview

    client = alpaca_paper.client_from_environment()
    day = date.fromisoformat(SESSION)
    proposal = dict(session=SESSION, request_id="a" * 64, plan_digest="b" * 64, exposure="1",
                    account=dict(account=EXPECTED_ID, session=SESSION, prior_equity="50000.01", cash="50000.01",
                                 assets={"SPY": OTHER_ID}, balances={}, quotes={}),
                    legs=[dict(symbol="SPY", starting_shares="0", notional="125.25", asset_id=OTHER_ID)])
    selected = rc1_preview._compile(proposal, bind_account=True)
    key = selected.saved["request_id"]
    with psycopg.connect(paper_db, autocommit=True) as db, paper_coordination.connect(paper_coordinator) as coord:
        postgres.save_result(db, key, selected.saved, target=day, payload=proposal)
        assert paper_open.load_plan(db, client, day, key)["reason"] == "INVALID_SAVED_PLAN"
        approval = paper_coordination.approve(coord, selected.saved, client.account_id, day)
        def execute():
            return paper_open.execute_approved(db, client, coord, day, selected, approval)
        if fault == "changed":
            proposal["legs"][0]["starting_shares"] = "1"
            assert execute()["reason"] == "RC1_PREVIEW_MISMATCH"
            paper_cli.assert_not_called()
            return
        asset = dict(ASSET, id=OTHER_ID if fault != "asset" else EXPECTED_ID)
        positions = [dict(POSITION, symbol="SPY")] if fault == "balance" else []
        account = dict(TRADING_ACCOUNT, status="ACTIVE", last_equity="50000.01", trade_suspended_by_user=False)
        checks = Mock(side_effect=[response(account), order_not_found(), response(CLOCK),
                                   response(asset), response(positions), response([])])
        sent = []
        def broker(request, *, timeout):
            if request.get_method() != "POST":
                return checks()
            sent.append(json.loads(request.data))
            return response(dict(sent[0], id=ORDER["id"], status="filled", filled_qty="0.25",
                                 filled_at=CLOCK["timestamp"], filled_avg_price="501"))
        paper_cli.side_effect = broker
        result = execute()
        if fault == "ok":
            assert result["status"] == "reconciled"
            assert execute() == result
            assert len(sent) == 1 and sent[0]["notional"] == "125.25"
            verify_preview_activity(db, coord, selected, approval, day)
        else:
            assert result["reason"] == ("PAPER_ASSET_ID_MISMATCH" if fault == "asset"
                                        else "PAPER_STARTING_BALANCE_MISMATCH")
            assert not sent


def verify_preview_activity(db, coordinator, selected, approval, day):
    from decimal import Decimal as D
    from uuid import UUID
    from stocker_batch import rc1_reconcile, v3_broker, v3_statement
    from test_v3_feed import listing

    prior = v3_statement.Statement(account=EXPECTED_ID, session="2026-11-25", cash="50000.01")
    positions = (v3_broker.Position(symbol="SPY", qty="0.25", asset_id=OTHER_ID, side="long"),)
    names = {"SPY": listing(day, ticker="SPY", asset_id=UUID(OTHER_ID))}
    trade = dict(id="fill-1", activity_type="FILL", order_id=ORDER["id"], price="501", side="buy",
                 symbol="SPY", qty="0.1", transaction_time=CLOCK["timestamp"])
    final = dict(trade, id="fill-2", qty="0.15")

    def check(activities, held=positions, cash="49874.76"):
        observed = v3_broker.Snapshot(UUID(EXPECTED_ID), day, D(cash), held, v3_broker.capture(day, activities))
        return rc1_reconcile.reconcile(db, coordinator, selected, approval, prior, observed, names)

    statement = check([trade, final])
    assert statement.seen == {"fill-1", "fill-2"} and statement.cash == D("49874.76")
    assert check([final, trade]) == statement
    for changed in ([], [trade], [trade, dict(final, side="sell")], [trade, dict(final, price="502")],
                    [trade, dict(final, order_id=OTHER_ID)], [trade, final, dict(final, id="extra")]):
        with pytest.raises(alpaca_paper.PaperReadBlocked):
            check(changed)
    with pytest.raises(alpaca_paper.PaperReadBlocked):
        check([trade, final], held=())
    with pytest.raises(alpaca_paper.PaperReadBlocked):
        check([trade, final], cash="49874.77")
    coordinator.execute("DELETE FROM stocker_rebuild.paper_submission_claims WHERE approval_id=%s", (approval,))
    with pytest.raises(alpaca_paper.PaperReadBlocked):
        check([trade, final])
