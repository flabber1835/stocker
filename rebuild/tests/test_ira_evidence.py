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
        marks = [dict(asset_id=a["id"], symbol=a["symbol"], session="2026-12-30", raw_close="19.240123459")
                 for a in TARGETS]
        self.model = dict(assets=deepcopy(TARGETS), close="2026-12-30", next="2026-12-31", marks=marks,
                          basis="prior-close-v1", lineage="a" * 64, shared_sha256="b" * 64, receipt="c" * 64,
                          deadline=_ms("2026-12-31T21:45:00Z"))
        self.now = _ms("2026-12-31T14:33:00Z")
        self.trading = Wire()
        self.hosts = {"api.alpaca.markets": self.trading}
        self.clock = dict(timestamp="2026-12-31T09:32:59.999999999-05:00", is_open=True,
                          next_open="2027-01-04T09:30:00-05:00", next_close="2026-12-31T16:00:00-05:00")
        self.activities = []
        self.trading.rows.insert(6, self.activities)
        self.trading.rows.append(self.clock)
        self.first, self.last = self.trading.rows[0], self.trading.rows[7]
        for row in self.first, self.last:
            row.update(account_type="ira", ira_type="roth", pending_reg_taf_fees="0", intraday_adjustments="0")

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
            assert "quotes" not in path and "stocks" not in path
            assert headers == {"APCA-API-KEY-ID": DUMMY["key"], "APCA-API-SECRET-KEY": DUMMY["secret"]}
            assert not any(s in path for s in [ID, NUMBER, *DUMMY.values()])
        for origin, timeout, check, verify in wire.options:
            assert host == origin and 0 < timeout <= 8 and check and verify == ssl.CERT_REQUIRED
    assert capsys.readouterr() == ("", "")


def test_exact_routes_redaction_typed_private_only_and_no_authority(data):
    report, private = data.inspect()
    assert report == dict(version=1, held=True, trading=False, bound=False, identity=True, roth="broker",
                          assets=2, positions=0, orders=0, activities=0, obligations="clear", funding="observed",
                          clock="opening", marks=2, missing=0, issue="none")
    assert private.account == UUID(ID) and private.power == Decimal("753.199999999999")
    assert private.cash == private.equity == Decimal("753.218")
    assert private.approved_cap is private.settled is None and not private.trading
    assert private.multiplier == private.max_multiplier == 1
    assert private.positions == private.activities == private.orders == ()
    assert private.marks[0].raw_close == Decimal("19.240123459") and private.marks[1].asset == UUID(BILL)
    assert private.marks[0].session == private.close != private.opening
    assert private.lineage == "a" * 64 and private.shared_sha256 == "b" * 64 and private.receipt == "c" * 64
    assert private.is_open and private.broker.utcoffset().total_seconds() == 0
    for token in (ID, NUMBER, "753.21", EQUITY, BILL, "ABCDEFG", "19.240", "b" * 64, *DUMMY.values()):
        assert token not in repr(private) + json.dumps(report)
    paths = [p for _, p, _ in data.trading.paths]
    assert paths[:6] == SNAPSHOT + ["/v2/assets/" + a["id"] for a in TARGETS]
    assert paths[7:] == SNAPSHOT + ["/v2/clock"]
    activity = urlsplit(paths[6])
    assert activity.path == "/v2/account/activities"
    assert parse_qs(activity.query) == {"page_size": ["100"], "after": ["2026-12-30T20:59:59Z"]}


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
    assert not data.trading.opened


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
    assert len(data.trading.paths) == index + 1


@pytest.mark.parametrize("index", [9, 10])
def test_changed_position_or_open_order_disqualifies(data, index):
    data.trading.rows[index] = [{"id": EQUITY}]
    report = data.report()
    assert report["issue"] == "changed" and not report["identity"]


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("change", [
    {"asset_id": ID}, {"symbol": "OTHER"}, {"session": "2026-12-29"}, {"session": "2026-12-31"},
    {"raw_close": "0.00"}, {"raw_close": "-1"}, {"raw_close": True}, {"raw_close": 2.25},
    {"raw_close": "0.0000000001"}, {"raw_close": "100000000000"}, {"raw_close": "NaN"}, {"ask": "1"},
])
def test_exact_prior_close_required_before_account_access(data, index, change):
    data.model["marks"][index].update(change)
    report, sample = data.inspect()
    assert report["marks"] == 0 and report["issue"] == "marks" and sample is None
    assert not data.trading.opened


@pytest.mark.parametrize("kind", ["missing", "extra", "basis", "lineage", "receipt", "shared_sha256", "duplicate"])
def test_incomplete_or_legacy_inputs_never_fall_back(data, kind):
    marks = data.model["marks"]
    if kind == "missing":
        marks.pop()
    elif kind == "extra":
        marks.append(marks[0])
    elif kind == "duplicate":
        marks[1] = marks[0]
    else:
        data.model[kind] = "0" * 64
    report, sample = data.inspect()
    assert sample is None and not data.trading.paths and report["issue"] == "marks"


@pytest.mark.parametrize("change", [
    {"is_open": False}, {"is_open": 1}, {"next_open": "2027-01-01T14:30:00Z"},
    {"next_close": "2026-12-31T18:00:00Z"}, {"timestamp": "2026-12-31T14:32:57.999999Z"},
    {"timestamp": "2026-12-31T14:33:03Z"}, {"timestamp": "2026-12-31T14:33:00"},
])
def test_broker_clock_conflicts_block_opening(data, change):
    data.clock.update(change)
    assert data.report()["issue"] == "clock"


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
    report = data.report()
    assert report["issue"] == ("none" if window == "opening" else "window")
    assert report["clock"] == window and report["held"] and not report["trading"]


def test_preopen_can_check_prior_close_but_no_opening_evidence(data):
    stamp = "2026-12-31T13:00:00Z"
    data.now = _ms(stamp)
    data.clock.update(timestamp=stamp, is_open=False, next_open="2026-12-31T14:30:00Z")
    report = data.report()
    assert report["issue"] == "window" and report["clock"] == "closed" and report["marks"] == 2


def test_time_used_by_final_inventory_invalidates_the_group(data):
    def delay():
        if len(data.trading.paths) == 10:
            data.now += 2001
            data.clock["timestamp"] = "2026-12-31T14:33:02.001Z"

    data.trading.after_read = delay
    assert data.report()["issue"] == "stale"


@pytest.mark.parametrize("changed", [True, False])
def test_paired_identity_pin_is_independent_of_clock_freshness(data, changed):
    if changed:
        data.last["id"] = BILL
    data.clock["timestamp"] = "2026-12-31T14:32:00Z"
    verified = []
    report, sample = evidence.inspect(DUMMY, NUMBER, data.model, on_identity=verified.append)
    assert verified == ([] if changed else [UUID(ID)])
    assert sample is None and report["issue"] == ("identity" if changed else "clock")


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
    assert data.report()["issue"] == "activities" and len(data.trading.paths) == 7
