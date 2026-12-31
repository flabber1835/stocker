"""All GETs terminate at synthetic transports. No broker or deployed service."""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import json
import socket
import ssl
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest

from aegis_ira import evidence, observer
from test_ira_observer import BILL, DUMMY, EQUITY, ID, NUMBER, SNAPSHOT, TARGETS, Wire


def _ms(text):
    return int(datetime.fromisoformat(text).timestamp() * 1000)


class Fixture:
    def __init__(self):
        self.model = dict(assets=deepcopy(TARGETS), close="2026-12-30", next="2026-12-31",
                          deadline=_ms("2026-12-31T21:45:00Z"))
        self.now = _ms("2026-12-31T14:33:00Z")
        self.trading, self.sip = Wire(), Wire()
        self.hosts = {"api.alpaca.markets": self.trading, "data.alpaca.markets": self.sip}
        self.clock = dict(timestamp="2026-12-31T09:32:59.999999999-05:00", is_open=True,
                          next_open="2027-01-04T09:30:00-05:00", next_close="2026-12-31T16:00:00-05:00")
        self.activities = []
        self.trading.rows.insert(6, self.activities)
        self.trading.rows.append(self.clock)
        self.first, self.last = self.trading.rows[0], self.trading.rows[7]
        for row in self.first, self.last:
            row.update(account_type="ira", ira_type="roth", pending_reg_taf_fees="0", intraday_adjustments="0")
        self.quotes = {a["symbol"]: {"bp": 19.24, "ap": 19.25, "bs": 6, "as": 5, "t": "2026-12-31T14:32:59Z"}
                       for a in TARGETS}
        self.sip.rows = [{"quotes": self.quotes}]

    def connect(self, host, **kwargs):
        if host not in self.hosts:
            pytest.fail("Unexpected HTTPS origin")
        return self.hosts[host].connect(host, **kwargs)

    def inspect(self):
        return evidence.inspect(DUMMY, NUMBER, self.model)

    def report(self):
        return evidence.observe(DUMMY, NUMBER, self.model)


@pytest.fixture
def data(monkeypatch, capsys):
    case = Fixture()
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("Unexpected network"))
    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", lambda self: None)
    monkeypatch.setattr(observer, "HTTPSConnection", case.connect)
    monkeypatch.setattr(observer, "time_ns", lambda: case.now * 1_000_000)
    yield case
    for host, wire in case.hosts.items():
        assert wire.opened == wire.closed <= 1
        for method, path, headers in wire.paths:
            assert method == "GET"
            assert headers == {"APCA-API-KEY-ID": DUMMY["key"], "APCA-API-SECRET-KEY": DUMMY["secret"]}
            assert not any(s in path for s in [ID, NUMBER, *DUMMY.values()])
        for origin, timeout, check, verify in wire.options:
            assert host == origin and 0 < timeout <= 8 and check and verify == ssl.CERT_REQUIRED
    assert capsys.readouterr() == ("", "")


def test_exact_routes_redaction_typed_private_only_and_no_authority(data):
    report, private = data.inspect()
    assert report == dict(version=1, held=True, trading=False, bound=False, identity=True, roth="broker",
                          assets=2, positions=0, orders=0, activities=0, obligations="clear", funding="observed",
                          clock="opening", quotes=2, missing=0, issue="none")
    assert private.account == UUID(ID) and private.power == Decimal("753.199999999999")
    assert private.cash == private.equity == Decimal("753.218")
    assert private.approved_cap is private.settled is None and not private.trading
    assert private.multiplier == private.max_multiplier == 1
    assert private.positions == private.activities == private.orders == ()
    assert private.quotes[0].bid == Decimal("19.24") and private.quotes[1].asset == UUID(BILL)
    assert private.is_open and private.broker.utcoffset().total_seconds() == 0
    for token in (ID, NUMBER, "753.21", EQUITY, BILL, "ABCDEFG", *DUMMY.values()):
        assert token not in repr(private) + json.dumps(report)
    paths = [p for _, p, _ in data.trading.paths]
    assert paths[:6] == SNAPSHOT + ["/v2/assets/" + a["id"] for a in TARGETS]
    assert paths[7:] == SNAPSHOT + ["/v2/clock"]
    activity = urlsplit(paths[6])
    assert activity.path == "/v2/account/activities"
    assert parse_qs(activity.query) == {"page_size": ["100"], "after": ["2026-12-30T20:59:59Z"]}
    (_, path, _), = data.sip.paths
    url = urlsplit(path)
    assert url.path == "/v2/stocks/quotes/latest"
    assert parse_qs(url.query) == dict(symbols=["ABCDEFG,BIL"], feed=["sip"], currency=["USD"])


@pytest.mark.parametrize("change", [
    {"next": "2027-01-04"}, {"close": "2026-12-29"}, {"next": "20261231"},
    {"close": "not-a-date"}, {"deadline": True}, {"deadline": 1}, {"deadline": 10**16},
    {"server": "anything"}, {"assets": [TARGETS[0]]}, {"assets": [TARGETS[1]] * 2},
    {"assets": [dict(id=EQUITY, symbol="X,Y"), TARGETS[1]]},
])
def test_invalid_input_never_opens_a_socket(data, change):
    data.model.update(change)
    report = data.report()
    assert report["issue"] in ("input", "stale") and report["missing"] == -1
    assert not data.trading.opened and not data.sip.opened


@pytest.mark.parametrize("index,fields,issue", [
    (0, {"id": "bad"}, "identity"), (0, {"account_number": "different"}, "identity"),
    (0, {"ira_type": "traditional"}, "identity"), (0, {"shorting_enabled": True}, "restriction"),
    (0, {"multiplier": "2"}, "restriction"), (0, {"currency": "CAD"}, "restriction"),
    (0, {"pending_transfer_out": "2"}, "obligations"), (0, {"accrued_fees": "0.01"}, "obligations"),
    (1, {"fractional_trading": False}, "configuration"), (1, {"suspend_trade": True}, "configuration"),
    (4, {"symbol": "OTHER"}, "asset"), (4, {"id": BILL}, "asset"), (4, {"status": "inactive"}, "asset"),
    (5, {"class": "crypto"}, "asset"), (5, {"tradable": 1}, "asset"), (5, {"fractionable": False}, "asset"),
    (7, {"id": EQUITY}, "identity"), (7, {"cash": "0"}, "changed"), (8, {"suspend_trade": True}, "changed"),
    (7, {"ira_type": "traditional", "cash": "0"}, "identity"), (7, {"account_number": "OTHER"}, "identity"),
])
def test_invalid_before_or_changed_between_snapshots_cannot_confirm_identity(data, index, fields, issue):
    data.trading.rows[index].update(fields)
    report, proof = data.inspect()
    assert proof is None and report["issue"] == issue and not report["identity"]
    assert len(data.trading.paths) == index + 1 and not data.sip.opened


@pytest.mark.parametrize("index", [9, 10])
def test_changed_position_or_open_order_disqualifies(data, index):
    data.trading.rows[index] = [{"id": EQUITY}]
    report = data.report()
    assert report["issue"] == "changed" and not report["identity"] and not data.sip.opened


@pytest.mark.parametrize("asset", ["BIL", "ABCDEFG"])
@pytest.mark.parametrize("change", [
    {"ap": 19.24}, {"bp": 20}, {"bp": 0}, {"bp": True}, {"bp": "19.24"}, {"bs": 0}, {"as": -1},
    {"as": True}, {"t": "2026-12-31T14:32:57.999999Z"}, {"t": "2026-12-31T14:33:00.000001Z"},
    {"t": "2026-12-31T14:33:00"}, {"t": "bad"},
])
def test_both_sides_and_every_symbol_required_at_the_open(data, asset, change):
    data.quotes[asset].update(change)
    report, sample = data.inspect()
    assert report["quotes"] == 0 and report["issue"] == "quotes" and sample is None


@pytest.mark.parametrize("kind", ["missing", "extra", "pagination", "denied", "redirect", "duplicate"])
def test_no_sip_substitute_paging_or_partial_quotes(data, kind):
    if kind == "missing":
        del data.quotes["BIL"]
    elif kind == "extra":
        data.quotes["EXTRA"] = data.quotes["BIL"]
    elif kind == "pagination":
        data.sip.rows[0]["next_page_token"] = "more"
    elif kind == "duplicate":
        data.sip.bytes = b'{"quotes":{},"quotes":{}}'
    else:
        data.sip.status = 403 if kind == "denied" else 302
    report, sample = data.inspect()
    assert sample is None and len(data.sip.paths) == 1
    assert report["issue"] in ("quotes", "response", "transport")


@pytest.mark.parametrize("change", [
    {"is_open": False}, {"is_open": 1}, {"next_open": "2027-01-01T14:30:00Z"},
    {"next_close": "2026-12-31T18:00:00Z"}, {"timestamp": "2026-12-31T14:32:57.999999Z"},
    {"timestamp": "2026-12-31T14:33:03Z"}, {"timestamp": "2026-12-31T14:33:00"},
])
def test_broker_clock_conflicts_block_before_quote_request(data, change):
    data.clock.update(change)
    assert data.report()["issue"] == "clock"
    assert not data.sip.opened


@pytest.mark.parametrize("at,window", [
    ("14:31:59Z", "outside"), ("14:32:00Z", "opening"), ("14:44:59Z", "opening"),
    ("14:45:00Z", "outside"), ("21:00:00Z", "closed"),
])
def test_opening_is_only_a_timing_observation(data, at, window):
    stamp = "2026-12-31T" + at
    data.now = _ms(stamp)
    data.clock["timestamp"] = stamp
    if window == "closed":
        data.clock.update(is_open=False, next_close="2027-01-04T21:00:00Z")
    for q in data.quotes.values():
        q["t"] = stamp
    report = data.report()
    assert report["issue"] == ("none" if window == "opening" else "window")
    assert report["clock"] == window and report["held"] and not report["trading"]


def test_preopen_can_check_feed_but_no_opening_evidence(data):
    stamp = "2026-12-31T13:00:00Z"
    data.now = _ms(stamp)
    data.clock.update(timestamp=stamp, is_open=False, next_open="2026-12-31T14:30:00Z")
    for q in data.quotes.values():
        q["t"] = "2026-12-30T21:00:00Z"
    report = data.report()
    assert report["issue"] == "window" and report["clock"] == "closed" and report["quotes"] == 2


def test_time_used_by_last_request_invalidates_the_group(data):
    data.sip.after_read = lambda: setattr(data, "now", data.now + 2001)
    assert data.report()["issue"] == "stale"


@pytest.mark.parametrize("changed", [True, False])
def test_paired_identity_pin_is_independent_of_quote_freshness(data, changed):
    if changed:
        data.last["id"] = BILL
    data.quotes["BIL"]["t"] = "2026-12-31T14:32:00Z"
    verified = []
    report, sample = evidence.inspect(DUMMY, NUMBER, data.model, on_identity=verified.append)
    assert verified == ([] if changed else [UUID(ID)])
    assert sample is None and report["issue"] == ("identity" if changed else "quotes")


@pytest.mark.parametrize("name", observer._OBLIGATIONS)
@pytest.mark.parametrize("missing", [True, False])
def test_absent_or_null_debits_never_establish_available_funds(data, name, missing):
    for row in data.first, data.last:
        if missing:
            del row[name]
        else:
            row[name] = None
    report, sample = data.inspect()
    assert dict(sample.obligations)[name] is None and sample.settled is None
    bits = {"accrued_fees": 1, "pending_transfer_in": 2, "pending_transfer_out": 4,
            "pending_reg_taf_fees": 8, "intraday_adjustments": 16}
    assert report["missing"] == bits[name]
    assert report["issue"] == "obligations" and report["obligations"] == report["funding"] == "unknown"


def test_visible_transfer_does_not_obscure_other_unknown_obligations(data):
    data.first.update(pending_transfer_in="0.01", accrued_fees=None, intraday_adjustments=None)
    report = data.report()
    assert report["missing"] == 17 and report["issue"] == "obligations"
    assert report["obligations"] == "present" and report["funding"] == "unknown"


@pytest.mark.parametrize("money,expected", [("0", "empty"), ("0.009", "empty"), ("753", "discrepancy")])
def test_unsafe_funding_is_distinct_from_observed_limits(data, money, expected):
    for row in data.first, data.last:
        row.update(cash=money, equity=money, buying_power="740" if money == "753" else money)
    report = data.report()
    assert report["issue"] == "funding" and report["funding"] == expected


def test_owner_metadata_never_upgraded_to_broker_confirmation(data):
    for row in data.first, data.last:
        del row["ira_type"]
    assert data.report()["roth"] == "owner"


@pytest.mark.parametrize("subject", ["positions", "orders", "activities"])
def test_nonempty_first_formation_is_private_and_held(data, subject):
    if subject == "positions":
        for index in (2, 9):
            data.trading.rows[index] = [dict(asset_class="us_equity", symbol="BIL", asset_id=BILL, side="long",
                                             qty="0.123456789")]
    elif subject == "orders":
        for index in (3, 10):
            data.trading.rows[index] = [dict(id=EQUITY)]
    else:
        data.activities.append(dict(id="1::2", activity_type="FILL"))
    report, sample = data.inspect()
    assert len(getattr(sample, subject)) == 1 and report[subject] == 1
    assert report["issue"] == subject and report["funding"] == "unknown"


@pytest.mark.parametrize("count", [2, 100])
def test_repeated_or_truncated_activities_never_prove_funding(data, count):
    # A full page must fail independently of duplicate ID detection.
    data.activities.extend(dict(id=f"1::{i if count == 100 else 2}", activity_type="FEE", net_amount="-0.01")
                           for i in range(count))
    assert data.report()["issue"] == "activities" and not data.sip.opened
