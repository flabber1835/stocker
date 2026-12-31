"""No credentials or external requests. Replace the HTTPS boundary even on invalid-input paths."""
from decimal import Decimal
from email.utils import formatdate
from http.client import HTTPSConnection, IncompleteRead
from io import BytesIO
import json
import ssl
from unittest.mock import Mock

import pytest

from aegis_ira import observer


NUMBER = "000001ABCD"
DUMMY = {"key": "exampleKey", "secret": "dummyOnly!"}
EQUITY = "12545678-0000-4321-8222-abcdef123456"
BILL = "ba45ac34-0952-43c4-84a9-becdef123456"
ID = "192f4545-9440-4401-8081-000000000001"
TARGETS = [{"id": EQUITY, "symbol": "ABCDEFG"}, {"id": BILL, "symbol": "BIL"}]
MODEL = {"assets": TARGETS, "deadline": 10001}
FUNDED = {"funding": "illustrated", "equities": 1, "sleeve": True}
SNAPSHOT = ["/v2/account", "/v2/account/configurations", "/v2/positions", "/v2/orders?status=open&limit=500"]
EXPECTED = SNAPSHOT + ["/v2/assets/" + a["id"] for a in TARGETS] + SNAPSHOT


def snapshot():
    account = dict(id=ID, account_number=NUMBER, status="ACTIVE", currency="USD", multiplier="1",
                   trading_blocked=False, account_blocked=False, transfers_blocked=False, shorting_enabled=False,
                   trade_suspended_by_user=False, pending_transfer_in="0", pending_transfer_out="0", accrued_fees="0",
                   cash="753.218", equity="753.218", buying_power="753.199999999999",
                   long_market_value="0", short_market_value="0")
    return [account, dict(fractional_trading=True, suspend_trade=False, max_margin_multiplier="1"), [], []]


class Wire:
    """Responses in strict request order. The observer may only issue a prefix of EXPECTED."""

    def __init__(self):
        self.rows = snapshot() + [dict(a, status="active", tradable=True, fractionable=True,
                                       **{"class": "us_equity"}) for a in TARGETS] + snapshot()
        self.funding = Mock(return_value=FUNDED)
        self.paths = []
        self.expected = EXPECTED
        self.status = 200
        self.closed = self.opened = 0
        self.sock = Mock()
        self.will_close = False
        self.chunked = True
        self.isclosed = Mock(return_value=True)
        self.headers = {"Content-Type": "application/json; charset=UTF-8", "Transfer-Encoding": "chunked"}
        self.per_request = {}
        self.bytes = None
        self.after_read = lambda: None
        self.options = []

    def connect(self, host, *, timeout, context):
        self.opened += 1
        self.options.append((host, timeout, context.check_hostname, context.verify_mode))
        return self

    def request(self, method, path, *, headers):
        self.paths.append((method, path, headers))

    def getresponse(self):
        return self

    def getheader(self, key, default=None):
        if key == "Date":
            default = formatdate(observer.time_ns() // 1_000_000_000, usegmt=True)
        return self.per_request.get(len(self.paths), {}).get(key, self.headers.get(key, default))

    def read(self, size):
        self.after_read()
        if self.bytes is not None:
            return self.bytes[:size]
        return json.dumps(self.rows.pop(0)).encode()[:size]

    def close(self):
        self.closed += 1

    def run(self, provider=DUMMY, number=NUMBER, model=MODEL):
        return observer.observe(provider, number, model, self.funding)

    def blocked(self, code, **kwargs):
        report = self.run(**kwargs)
        assert report["result"] == "blocked" and report["reason"] == code
        assert report["funding"] == "unchecked" and not self.funding.called
        self.private(report)
        return report

    @staticmethod
    def private(report):
        assert set(report) == {"result", "reason", "identity", "roth", "obligations", "positions", "orders", "assets",
                               "funding", "equities", "sleeve"}
        raw = json.dumps(report)
        for value in (NUMBER, ID, EQUITY, BILL, "753.21", *DUMMY.values(), "EXAMPLE PRIVATE", "ABCDEFG"):
            assert value not in raw


@pytest.fixture(autouse=True)
def wire(monkeypatch, capsys):
    wire = Wire()
    monkeypatch.setattr(observer, "HTTPSConnection", wire.connect)
    monkeypatch.setattr(observer, "time_ns", lambda: 10000 * 1_000_000)
    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", lambda self: None)
    yield wire
    assert wire.opened == wire.closed == int(bool(wire.paths))
    assert [path for _, path, _ in wire.paths] == wire.expected[:len(wire.paths)]
    for method, _, headers in wire.paths:
        assert method == "GET"
        assert headers == {"APCA-API-KEY-ID": DUMMY["key"], "APCA-API-SECRET-KEY": DUMMY["secret"]}
    for host, timeout, hostname_check, verify in wire.options:
        assert host == "api.alpaca.markets" and 0 < timeout <= 8
        assert hostname_check and verify == ssl.CERT_REQUIRED
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("fields,source", [({}, "owner"), (dict(account_type="ira", account_sub_type="roth"), "broker")])
def test_ordered_reads_before_illustration_and_private_report(wire, fields, source):
    for i in (0, 6):
        wire.rows[i].update(fields)

    def checked(model, capacity):
        assert not wire.rows and model == MODEL
        assert type(capacity) is Decimal and str(capacity) == "753.19"
        return FUNDED

    wire.funding.side_effect = checked
    report = wire.run()
    assert report == dict(result="observed", reason="none", identity=True, roth=source, obligations="unknown",
                          positions=0, orders=0, assets=2, **FUNDED)
    wire.private(report)


@pytest.mark.parametrize("cash,status", [("0", "unfunded"), ("0.299999999999", "insufficient")])
def test_no_partial_or_assumed_funding(wire, cash, status):
    for i in (0, 6):
        wire.rows[i].update(cash=cash, equity=cash)
    wire.funding.return_value = dict(funding=status, equities=0, sleeve=False)
    report = wire.run()
    assert report["result"] == "observed" and report["funding"] == status
    wire.funding.assert_called_once_with(MODEL, Decimal("0.00" if cash == "0" else "0.29"))


@pytest.mark.parametrize("kwargs", [
    dict(provider={**DUMMY, "url": "example.invalid"}), dict(provider={**DUMMY, "key": "key\r\nheader"}),
    dict(provider={**DUMMY, "secret": "secret\nInjected"}), dict(provider=None),
    dict(number="12345"), dict(number=1234567), dict(number=NUMBER + "\n"),
    dict(model={"assets": TARGETS}), dict(model=dict(MODEL, deadline=True)), dict(model=dict(MODEL, assets=[])),
    dict(model=dict(MODEL, assets=TARGETS[:1])), dict(model=dict(MODEL, assets=TARGETS * 2)),
    dict(model=dict(MODEL, assets=[TARGETS[1], dict(id=EQUITY, symbol="BIL")])),
    dict(model=dict(MODEL, assets=[TARGETS[1], dict(id=BILL, symbol="TEST")])),
    dict(model=dict(MODEL, assets=[dict(id=BILL + "/../orders", symbol="BIL")])),
])
def test_invalid_input_precedes_network(wire, kwargs):
    wire.blocked("input", **kwargs)
    assert not wire.paths


@pytest.mark.parametrize("path", ["/v2/orders", "/v2/orders?status=all", "/v2/positions/ABC", "/v2/account/",
                                  "/v2/assets/AAPL", "/v2/assets/" + EQUITY.upper(), "https://example.invalid"])
def test_no_other_route(wire, path):
    with pytest.raises(observer._Blocked):
        observer._Reader(DUMMY, MODEL["deadline"]).get(path)
    assert not wire.paths


@pytest.mark.parametrize("fields,reason", [
    (dict(account_number="000001ABCE"), "identity"), (dict(account_number=None), "missing"),
    (dict(id=ID.upper()), "identity"), (dict(id="00000000-0000-0000-0000-000000000000"), "identity"),
    (dict(id=False), "identity"), (dict(account_type="trading"), "subtype"),
    (dict(account_sub_type="traditional"), "subtype"), (dict(account_subtype=None), "subtype"),
    (dict(account_sub_type="roth", ira_type="roth"), "subtype"),
    (dict(currency="EUR"), "restriction"), (dict(status="ACCOUNT_UPDATED"), "restriction"),
    (dict(multiplier="2"), "restriction"), (dict(account_blocked=0), "restriction"),
    (dict(shorting_enabled=True), "restriction"), (dict(transfers_blocked=True), "restriction"),
    (dict(trading_blocked=True), "restriction"), (dict(trade_suspended_by_user=True), "restriction"),
    (dict(pending_transfer_out="1"), "obligations"), (dict(pending_transfer_in="0.1"), "obligations"),
    (dict(accrued_fees="0.0001"), "obligations"), (dict(pending_reg_taf_fees="1"), "obligations"),
    (dict(intraday_adjustments="-10"), "obligations"), (dict(cash="-0.01"), "obligations"),
    (dict(buying_power="-1"), "obligations"), (dict(cash="NaN"), "response"),
    (dict(cash=True), "response"), (dict(cash="1e2"), "response"), (dict(cash=1), "response"),
])
def test_account_must_pass_before_any_other_reads(wire, fields, reason):
    wire.rows[0].update(fields)
    outcome = wire.blocked(reason)
    if reason == "obligations":
        assert outcome["obligations"] == "present"
    assert len(wire.paths) == 1


@pytest.mark.parametrize("missing", [None, "pending_transfer_in", "pending_transfer_out", "accrued_fees",
                                     "pending_reg_taf_fees", "intraday_adjustments"])
def test_absent_obligation_evidence_is_never_assumed_zero(wire, missing):
    for i in (0, 6):
        wire.rows[i].update(pending_reg_taf_fees="0", intraday_adjustments="0.00")
        if missing:
            wire.rows[i][missing] = None
    outcome = wire.run()
    assert outcome["result"] == "observed" and outcome["obligations"] == ("unknown" if missing else "clear")


@pytest.mark.parametrize("index,key", [(0, "shorting_enabled"), (1, "suspend_trade"), (5, "fractionable")])
def test_missing_critical_evidence(wire, index, key):
    del wire.rows[index][key]
    wire.blocked("missing")


@pytest.mark.parametrize("index,fields,reason", [
    (0, dict(long_market_value="3.61"), "obligations"), (0, dict(equity="753.21"), "obligations"),
    (1, dict(suspend_trade=True), "configuration"), (1, dict(fractional_trading=1), "configuration"),
    (1, dict(max_margin_multiplier="4"), "configuration"), (4, dict(symbol="BIL"), "asset"),
    (4, dict(fractionable=False), "asset"), (4, dict(tradable="true"), "asset"),
    (4, dict(status="inactive"), "asset"), (4, {"class": "crypto"}, "asset"),
    (5, dict(id=EQUITY), "asset"), (5, dict(fractionable=1), "asset"),
    (6, dict(id=BILL), "identity"), (6, dict(buying_power="753.19"), "changed"),
    (6, dict(ira_type="traditional"), "subtype"), (6, dict(account_number="OTHER"), "identity"),
    (7, dict(suspend_trade=True), "changed"),
])
def test_checks_on_both_sides_of_asset_reads(wire, index, fields, reason):
    wire.rows[index].update(fields)
    wire.blocked(reason)
    if index >= 6:
        assert len(wire.paths) == index + 1


@pytest.mark.parametrize("index,rows,reason", [
    (2, [{}], "positions"), (3, [{}], "orders"), (8, [{}], "positions"), (9, [{}], "orders"),
    (3, [{}] * 500, "incomplete"), (9, [{}] * 501, "incomplete"), (2, {}, "response"), (9, [None], "response"),
])
def test_inventory_must_be_empty(wire, index, rows, reason):
    wire.rows[index] = rows
    wire.blocked(reason)


@pytest.mark.parametrize("payload", [
    b"", b"\xff", b"{", b'{"cash":"0","cash":"1"}', b'{"a":{"x":1,"x":2}}', b'{"bad":NaN}',
    b'{"bad":Infinity}', b'{"returned":"dummyOnly!"}', b" " * ((2 << 20) + 1),
], ids=["blank", "encoding", "invalid", "duplicate", "nested", "nan", "infinity", "echo", "oversize"])
def test_malformed_or_echoed_response(wire, payload):
    wire.bytes = payload
    wire.blocked("response")


@pytest.mark.parametrize("headers", [
    {"Content-Encoding": "gzip"}, {"Content-Type": "text/html"}, {"Transfer-Encoding": "binary"},
    {"Content-Length": "1"}, {"Content-Length": "2, 2"}, {"Content-Length": "98765432"},
    {"Content-Length": "2", "Transfer-Encoding": "chunked"},
])
def test_framing(wire, headers):
    wire.headers.update(headers)
    wire.blocked("response")


@pytest.mark.parametrize("bad", [
    {"Date": None}, {"Date": "Thu, 01 Jan 1970 00:00:10 GMT, Thu, 01 Jan 1970 00:00:10 GMT"},
    {"Transfer-Encoding": None}, {"Transfer-Encoding": None, "Content-Length": "1"},
    {"Link": ""}, {"X-Next-Page-Token": "opaque"}, {"Next-Page-Token": "opaque"},
    {"Content-Range": "items 0-0/2"}, {"Trailer": "Link"},
    {"X-Next-Page": "more"}, {"Continuation-Token": "opaque"}, {"X-Continuation-Token": "next"},
])
def test_unproven_completeness_rejected_at_every_endpoint(wire, bad):
    wire.per_request[4] = bad
    wire.blocked("response")
    assert len(wire.paths) == 4


def test_exact_length_and_fresh_http_date(wire):
    for i, row in enumerate(wire.rows, start=1):
        wire.per_request[i] = {"Transfer-Encoding": None, "Content-Length": str(len(json.dumps(row).encode()))}
    assert wire.run()["result"] == "observed"


@pytest.mark.parametrize("cut", ["unconsumed", "lost", "timeout"])
def test_do_not_retry_on_a_dropped_or_ambiguous_connection(wire, cut):
    if cut == "unconsumed":
        wire.isclosed.return_value = False
    if cut == "lost":
        wire.sock = None
    if cut == "timeout":
        wire.sock.settimeout.side_effect = TimeoutError()
    wire.blocked("response" if cut == "unconsumed" else "transport")
    assert len(wire.paths) == 1


@pytest.mark.parametrize("server_close, dropped", [(False, False), (True, False), (False, True)])
def test_full_book_connection_count_and_real_http_framing(wire, monkeypatch, server_close, dropped):
    # Use the standard parser and request writer over memory, without DNS or TLS traffic.
    sockets, sent = [], []
    assets = [dict(id=f"{i:08d}-0000-4321-8222-abcdef123456", symbol=f"A{i}") for i in range(20)]
    assets.append(TARGETS[-1])
    rows = snapshot() + [dict(a, status="active", tradable=True, fractionable=True,
                              **{"class": "us_equity"}) for a in assets] + snapshot()
    expected = SNAPSHOT + ["/v2/assets/" + a["id"] for a in assets] + SNAPSHOT

    class Local(HTTPSConnection):
        def connect(self):
            pytest.fail("Unexpected network connection")

    def connect(host, *, timeout, context):
        connection = Local(host, timeout=timeout, context=context)
        connection.sock = Mock()
        sockets.append(connection.sock)

        def response(*args):
            body = json.dumps(rows.pop(0)).encode()
            raw = (b"HTTP/1.1 200 OK\r\nDate: Thu, 01 Jan 1970 00:00:10 GMT\r\n"
                   b"Content-Type: application/json\r\n")
            if server_close:
                raw += b"Connection: close\r\n"
            if len(rows) % 2:
                raw += b"Content-Length: %d\r\n\r\n%s" % (len(body), body)
            else:
                raw += b"Transfer-Encoding: chunked\r\n\r\n%x\r\n%s\r\n0\r\n\r\n" % (len(body), body)
            return BytesIO(b"" if dropped and len(sent) == 2 else raw)

        connection.sock.makefile.side_effect = response
        connection.sock.sendall.side_effect = lambda data: sent.append(data.split(b" ")[1].decode())
        return connection

    monkeypatch.setattr(observer, "HTTPSConnection", connect)
    wire.funding.return_value = dict(FUNDED, equities=20)
    report = wire.run(model=dict(MODEL, assets=assets))
    assert report["reason"] == ("transport" if dropped else "none")
    assert sent == (expected[:2] if dropped else expected)
    assert len(sockets) == (29 if server_close else 1)
    assert all(sock.close.call_count == 1 for sock in sockets)
    assert sum(sock.settimeout.call_count for sock in sockets) == len(sent) - len(sockets)


@pytest.mark.parametrize("status", [206, 301, 401, 429, 500])
def test_no_redirect_no_retry(wire, status):
    wire.status = status
    wire.blocked("transport")
    assert len(wire.paths) == 1


@pytest.mark.parametrize("error", [TimeoutError("EXAMPLE PRIVATE"), IncompleteRead(b"EXAMPLE PRIVATE")])
def test_read_error_is_private(wire, error):
    wire.after_read = Mock(side_effect=error)
    wire.blocked("transport")


def test_expiration_before_call(wire):
    wire.blocked("stale", model=dict(MODEL, deadline=10000))
    assert not wire.opened


def test_expiration_mid_request(wire, monkeypatch):
    monkeypatch.setattr(observer, "monotonic", lambda: 100)
    wire.after_read = lambda: monkeypatch.setattr(observer, "monotonic", lambda: 160)
    wire.blocked("stale")
    assert len(wire.paths) == 1


@pytest.mark.parametrize("result", [
    dict(FUNDED, equities=True), dict(FUNDED, sleeve=1), dict(FUNDED, equities=2),
    dict(FUNDED, equities=0), dict(FUNDED, funding="insufficient"),
    dict(FUNDED, funding="unfunded", equities=0, sleeve=False),
    dict(FUNDED, order="EXAMPLE PRIVATE"), dict(FUNDED, funding="EXAMPLE PRIVATE"),
    dict(FUNDED, funding="model_blocked"), RuntimeError("EXAMPLE PRIVATE"),
])
def test_rehearsal_failure_always_private_and_blocked(wire, result):
    wire.funding.side_effect = [result]
    outcome = wire.run()
    assert outcome["result"] == "blocked" and outcome["reason"] == "funding"
    assert outcome["funding"] == "model_blocked"
    wire.private(outcome)


def test_only_bil_rehearsal(wire):
    del wire.rows[4]
    wire.expected = SNAPSHOT + ["/v2/assets/" + BILL] + SNAPSHOT
    wire.funding.return_value = dict(FUNDED, equities=0)
    report = wire.run(model=dict(MODEL, assets=TARGETS[1:]))
    assert report["result"] == "observed" and report["sleeve"] and not report["equities"]
