"""Synthetic Trading API responses. No account, credentials, or network."""
from copy import deepcopy
from datetime import UTC, datetime
from email.utils import format_datetime
import json
import socket
import ssl
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest

from aegis_ira import observer, session


PROVIDER = {"key": "syntheticKey", "secret": "testSecret!"}
NUMBER = "00000ABC"
ACCOUNT = dict(id="11111111-2323-4567-8888-999999999999", account_number=NUMBER,
               account_type="ira", ira_type="roth", status="ACTIVE", currency="USD", multiplier="1",
               account_blocked=False, trading_blocked=False, transfers_blocked=False, trade_suspended_by_user=False,
               shorting_enabled=False, pending_transfer_in="0", pending_transfer_out="0", cash="23.00",
               buying_power="20", equity="1027.27", last_equity="1000", long_market_value="1004.27",
               short_market_value="0")
TODAY = "2026-12-31"
CLOSE = "2026-12-31T21:00:00Z"


def epoch(value):
    return int(datetime.fromisoformat(value).timestamp()) * 1000


def observed(stamp, cents=1234, kind="intraday"):
    return dict(date=stamp[:10], kind=kind, timestamp=epoch(stamp), cents=cents)


def history(opening, stamp, prior, change):
    times = list(range(epoch(opening) // 1000, epoch(stamp) // 1000 + 1, 60))
    return dict(timestamp=times, base_value=1000, base_value_asof=prior, timeframe="1Min",
                profit_loss=[change] * len(times), equity=[round(1000 + change, 2)] * len(times),
                profit_loss_pct=[round(change / 1000, 4)] * len(times), cashflow={})


class Wire:
    def isclosed(self):
        return True

    def settimeout(self, timeout):
        assert 0 < timeout <= 8

    def __init__(self):
        self.now = epoch("2026-12-31T14:42:15Z")
        self.initial, self.final = deepcopy(ACCOUNT), deepcopy(ACCOUNT)
        self.history = history("2026-12-31T14:30:00Z", "2026-12-31T14:42:00Z", "2026-12-30", 12.34)
        self.activities = []
        self.daily = None
        self.calls = []
        self.hosts = []
        self.closed = 0
        self.sock = self
        self.will_close = False
        self.chunked = True
        self.status = 200
        self.headers = {"Content-Type": "application/json; charset=utf-8", "Transfer-Encoding": "chunked"}
        self.tick = 0
        self.payload = None

    def connect(self, host, *, timeout, context):
        self.hosts.append((host, timeout, context.check_hostname, context.verify_mode))
        return self

    def request(self, method, path, *, headers):
        self.calls.append((method, path, headers))

    def getresponse(self):
        return self

    def getheader(self, name, default=None):
        if name == "Date":
            default = format_datetime(datetime.fromtimestamp(self.now / 1000, UTC), usegmt=True)
        return self.headers.get(name, default)

    def read(self, limit):
        self.now += self.tick
        if self.payload is not None:
            return self.payload[:limit]
        rows = [self.initial, self.history, self.activities, self.final]
        if self.daily is not None:
            rows.insert(2, self.daily)
        return json.dumps(rows[len(self.calls) - 1]).encode()[:limit]

    def close(self):
        self.closed += 1

    def run(self):
        return session.observe(PROVIDER, NUMBER, {"deadline": self.now + 90_000})

    def report(self):
        return session.read_report(PROVIDER, NUMBER, {"deadline": self.now + 90_000})


@pytest.fixture(autouse=True)
def wire(monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected external request")

    result = Wire()
    monkeypatch.setattr(socket, "create_connection", offline)
    monkeypatch.setattr(observer, "HTTPSConnection", result.connect)
    monkeypatch.setattr(observer, "time_ns", lambda: result.now * 1_000_000)
    return result


def test_exact_read_boundary_and_no_model_or_account_values(wire):
    wire.final["equity"] = "2134.15"  # current account equity is not the historical session mark
    assert wire.run() == observed("2026-12-31T14:42:00Z")
    assert len(wire.calls) == 4 and wire.closed == 1
    assert wire.hosts == [("api.alpaca.markets", 8, True, ssl.CERT_REQUIRED)]
    for method, path, headers in wire.calls:
        assert method == "GET"
        assert headers == {"APCA-API-KEY-ID": PROVIDER["key"], "APCA-API-SECRET-KEY": PROVIDER["secret"]}
        assert all(value not in path for value in [NUMBER, ACCOUNT["id"], *PROVIDER.values()])
    paths = [urlsplit(call[1]) for call in wire.calls]
    assert paths[0].geturl() == paths[3].geturl() == "/v2/account"
    assert paths[1].path == "/v2/account/portfolio/history"
    assert parse_qs(paths[1].query) == dict(start=["2026-12-31T14:30:00Z"], end=["2026-12-31T14:42:00Z"],
                                          cashflow_types=["ALL"], intraday_reporting=["market_hours"],
                                          timeframe=["1Min"], pnl_reset=["per_day"])
    assert paths[2].path == "/v2/account/activities"
    assert parse_qs(paths[2].query) == dict(category=["non_trade_activity"], page_size=["100"],
                                           after=["2026-12-30T20:59:59Z"])


@pytest.mark.parametrize("when", [CLOSE, "2027-01-01T02:03:00Z", "2027-01-02T14:35:00Z", "2027-01-04T14:29:59Z"])
def test_close_is_final_regular_mark_through_holiday_and_weekend(wire, when):
    wire.now = epoch(when)
    wire.history = history("2026-12-31T14:30:00Z", CLOSE, "2026-12-30", -93.71)
    assert wire.run() == observed(CLOSE, -9371, "close")
    assert parse_qs(urlsplit(wire.calls[1][1]).query)["end"] == [CLOSE]


@pytest.mark.parametrize("opening,end,prior,kind", [
    ("2026-11-27T14:30:00Z", "2026-11-27T18:00:00Z", "2026-11-25", "close"),
    ("2026-03-09T13:30:00Z", "2026-03-09T13:30:00Z", "2026-03-06", "intraday"),
    ("2026-11-02T14:30:00Z", "2026-11-02T14:32:00Z", "2026-10-30", "intraday"),
])
def test_early_close_and_both_dst_transitions(wire, opening, end, prior, kind):
    wire.now = epoch(end)
    wire.history = history(opening, end, prior, 0)
    assert wire.run() == observed(end, 0, kind)


def test_dividend_and_fees_remain_in_return(wire):
    wire.activities = [dict(id="1::2", activity_type="DIV", net_amount="12.37"),
                       dict(id="1::3", activity_type="FEE", net_amount="-0.03")]
    wire.history["cashflow"] = {"DIV": [12.37] * 13, "CSD": [0] * 13}
    assert wire.run() == observed("2026-12-31T14:42:00Z")


@pytest.mark.parametrize("side", ["initial", "final"])
@pytest.mark.parametrize("field", ["pending_transfer_in", "pending_transfer_out"])
@pytest.mark.parametrize("value", [None, "missing"])
def test_ledger_does_not_prove_inconsistent_transfer_visibility(wire, side, field, value):
    if value is None:
        getattr(wire, side)[field] = None
    else:
        del getattr(wire, side)[field]
    assert wire.report() == {"issue": "cashflow"}


@pytest.mark.parametrize("missing", [True, False])
@pytest.mark.parametrize("after_hours", [True, False])
def test_consistently_optional_transfer_fields_allow_only_corroborated_return(wire, missing, after_hours):
    if after_hours:
        daily_pair(wire)
    for row in (wire.initial, wire.final):
        for field in ("pending_transfer_in", "pending_transfer_out"):
            if missing:
                del row[field]
            else:
                row[field] = None
    del wire.history["cashflow"]
    expected = observed(CLOSE, 100, "close") if after_hours else observed("2026-12-31T14:42:00Z")
    assert wire.report() == expected
    assert any("/account/activities?" in path for _, path, _ in wire.calls)


@pytest.mark.parametrize("detail", ["activity_page", "unexplained_activity", "ambiguous_activity",
                                     "history_flow", "transfer_visibility", "pending_amount"])
def test_detailed_flow_failure_stays_private_and_never_restores_missing_funds(wire, detail):
    for row in (wire.initial, wire.final):
        del row["pending_transfer_in"]
    if detail == "activity_page":
        wire.activities = [{}] * 100
    elif detail == "unexplained_activity":
        wire.activities = [dict(id="10::1", activity_type="CSD", net_amount="1")]
    elif detail == "ambiguous_activity":
        wire.activities = [dict(id="10::1", activity_type="DIV", net_amount="1")] * 2
    elif detail == "history_flow":
        wire.history["cashflow"]["CSD"] = [1, -1] + [0] * 11
    elif detail == "transfer_visibility":
        wire.final["pending_transfer_in"] = "0"
    elif detail == "pending_amount":
        wire.final["pending_transfer_in"] = "0.01"
    assert session.diagnose(PROVIDER, NUMBER, {"deadline": wire.now + 90_000}) == ({"issue": "cashflow"}, detail)


def test_missing_pending_fields_never_relax_the_history_checks(wire):
    for row in (wire.initial, wire.final):
        row["pending_transfer_out"] = None
    wire.history["profit_loss"][-1] = 0
    assert wire.report() == {"issue": "history"}


@pytest.mark.parametrize("field", ["accrued_fees", "pending_reg_taf_fees", "intraday_adjustments"])
def test_unattributed_debit_at_close_is_distinct_from_posted_fee(wire, field):
    wire.now = epoch(CLOSE)
    wire.history = history("2026-12-31T14:30:00Z", CLOSE, "2026-12-30", -0.01)
    wire.activities = [dict(id="1::2", activity_type="FEE", net_amount="-0.01")]
    wire.final[field] = "0.01"
    assert wire.report() == {"issue": "cashflow"}


def test_only_reconciled_dollars_determine_sign_and_amount(wire):
    wire.history["profit_loss_pct"] = [-0.35] * 13
    assert wire.report() == observed("2026-12-31T14:42:00Z")


@pytest.mark.parametrize("field,value", [
    ("id", "not-a-uuid"), ("account_number", "ABC"), ("status", "INACTIVE"), ("currency", "EUR"),
    ("ira_type", "traditional"), ("pending_transfer_in", "12.34"), ("pending_transfer_out", "1"),
    ("account_blocked", True), ("last_equity", "1001"), ("multiplier", "2"),
])
@pytest.mark.parametrize("side", ["initial", "final"])
def test_identity_and_transfer_guards_on_both_reads(wire, field, value, side):
    getattr(wire, side)[field] = value
    assert wire.run() is None
    if side == "initial" and field != "last_equity":
        assert len(wire.calls) == 1


def test_valid_but_different_uuid_cannot_finish_the_read(wire):
    wire.final["id"] = "22222222-2323-4567-8888-999999999999"
    assert wire.run() is None


@pytest.mark.parametrize("case", ["matched", "other", "changed"])
def test_paired_account_uuid_pin_supersedes_balance_and_history_evidence(wire, case):
    pin = UUID(int=98) if case == "other" else UUID(ACCOUNT["id"])
    if case == "changed":
        wire.final.update(id=str(UUID(int=98)), pending_transfer_out="10")
    report, detail = session.diagnose(PROVIDER, NUMBER, {"deadline": wire.now + 90_000}, account=pin)
    if case == "matched":
        assert report == observed("2026-12-31T14:42:00Z") and detail == "none"
    else:
        assert report == {"issue": "identity"} and detail == "identity"
        assert len(wire.calls) == (1 if case == "other" else 4)


@pytest.mark.parametrize("kind", ["CSD", "CSW", "ACATC", "ACATS", "JNLC", "JNLS", "UNKNOWN"])
@pytest.mark.parametrize("source", ["ledger", "history"])
def test_external_flows_veto_either_source_independently(wire, kind, source):
    if source == "ledger":
        wire.activities = [dict(id="1::2", activity_type=kind, net_amount="1")]
    else:
        wire.history["cashflow"][kind] = [0, -1, 1] + [0] * 10
    assert wire.run() is None


@pytest.mark.parametrize("count", [2, 100])
def test_duplicate_or_full_ledger_is_incomplete(wire, count):
    wire.activities = [dict(id=f"1::{i if count == 100 else 1}", activity_type="INT", net_amount="1")
                       for i in range(count)]
    assert wire.run() is None


@pytest.mark.parametrize("key,bad", [
    ("timeframe", "1D"), ("base_value_asof", TODAY), ("base_value", 0), ("base_value", True),
    ("equity", [None] * 13), ("equity", [1012.35] * 13), ("equity", [1012.34] * 12),
    ("profit_loss", [-12.34] * 13), ("profit_loss", ["12.34"] * 13), ("profit_loss_pct", []),
    ("timestamp", [epoch("2026-12-31T14:41:00Z") // 1000] * 13),
    ("cashflow", {"DIV": [1]}), ("cashflow", None), ("cashflow", {"CSD": [False] * 13})
])
def test_incomplete_conflicting_or_malformed_history(wire, key, bad):
    wire.history[key] = bad
    assert wire.run() is None


@pytest.mark.parametrize("stamp", ["2026-12-31T14:36:00Z", "2026-12-31T14:43:00Z"])
def test_stale_or_future_intraday_point(wire, stamp):
    wire.history = history("2026-12-31T14:30:00Z", stamp, "2026-12-30", 1)
    assert wire.run() is None


def test_point_expires_mid_request(wire):
    wire.now = epoch("2026-12-31T14:47:59Z")
    wire.tick = 250
    assert wire.run() is None


def test_last_intraday_minute_cannot_substitute_for_close(wire):
    wire.now = epoch(CLOSE)
    wire.history = history("2026-12-31T14:30:00Z", "2026-12-31T20:59:00Z", "2026-12-30", 1)
    assert wire.run() is None


def test_missing_asof_needs_independent_prior_close_during_session(wire):
    del wire.history["base_value_asof"]
    assert wire.report() == observed("2026-12-31T14:42:00Z")


def daily_pair(wire):
    wire.now = epoch("2027-01-02T15:30:00Z")
    wire.history = history("2026-12-31T14:30:00Z", "2026-12-31T20:59:00Z", "2026-12-30", 1)
    wire.daily = dict(timeframe="1D", equity=[1000, 1001], profit_loss=[0, 1], profit_loss_pct=[0, 0.001],
                      timestamp=[epoch(t) // 1000 for t in ("2026-12-31T00:00:00Z", "2027-01-01T00:00:00Z")])


@pytest.mark.parametrize("last_minute", [True, False])
def test_independently_corroborated_pair(wire, last_minute):
    daily_pair(wire)
    if not last_minute:
        wire.history = history("2026-12-31T14:30:00Z", CLOSE, "2026-12-30", 1)
        del wire.history["base_value_asof"]
    assert wire.report() == observed(CLOSE, 100, "close")
    assert len(wire.calls) == 5
    assert parse_qs(urlsplit(wire.calls[2][1]).query) == dict(
        timeframe=["1D"], start=["2026-12-30T21:00:00Z"], end=[CLOSE], cashflow_types=["ALL"])


@pytest.mark.parametrize("mutation,issue", [
    ({"equity": [999, 1001]}, "baseline"), ({"equity": [1000, 1001.01]}, "history"),
    ({"timestamp": [epoch(CLOSE) // 1000] * 2}, "history"), ({"profit_loss": [1]}, "history"),
    ({"cashflow": {"CSW": [0, -3]}}, "cashflow"),
])
def test_daily_corroboration_cannot_override_a_mismatch(wire, mutation, issue):
    daily_pair(wire)
    wire.daily.update(mutation)
    assert wire.report() == {"issue": issue}


def test_daily_label_in_future_is_not_evidence(wire):
    daily_pair(wire)
    wire.now = epoch(CLOSE)
    assert wire.run() is None


@pytest.mark.parametrize("issue", ["account", "identity", "baseline", "history", "cashflow",
                                   "transport", "stale", "unavailable"])
def test_only_fixed_diagnostics_return_to_operator(wire, issue):
    if issue == "account":
        wire.final["account_blocked"] = True
    elif issue == "identity":
        wire.initial["account_number"] = "123456"
    elif issue == "baseline":
        wire.history["base_value_asof"] = TODAY
    elif issue == "history":
        del wire.history["equity"]
    elif issue == "cashflow":
        wire.activities = [dict(activity_type="CSD")]
    elif issue == "transport":
        wire.status = 302
    elif issue == "stale":
        wire.now += 360_000
    else:
        PROVIDER_COPY = {**PROVIDER, "log": True}
        assert session.read_report(PROVIDER_COPY, NUMBER, {"deadline": wire.now + 1}) == {"issue": issue}
        return
    assert wire.report() == {"issue": issue}


def test_bell_during_read_invalidates_previous_close(wire):
    wire.now = epoch("2027-01-04T14:29:59Z")
    wire.tick = 250
    wire.history = history("2026-12-31T14:30:00Z", CLOSE, "2026-12-30", 1)
    assert wire.run() is None


@pytest.mark.parametrize("bad", [{"deadline": True}, {}, {"deadline": 0}, {"deadline": 10**15},
                                 {"deadline": 1, "target": 1}])
def test_invalid_or_expired_input_no_requests(wire, bad):
    assert session.observe(PROVIDER, NUMBER, bad) is None
    assert wire.calls == []


@pytest.mark.parametrize("code", [206, 301, 403, 429, 500])
def test_no_redirect_retry_or_partial_content(wire, code):
    wire.status = code
    assert wire.run() is None
    assert len(wire.calls) == wire.closed == 1


@pytest.mark.parametrize("header,value", [
    ("Content-Type", "text/html"), ("Content-Encoding", "gzip"), ("Date", "Wed, 30 Dec 2026 14:42:00 GMT"),
    ("Content-Length", "524289"), ("Content-Length", "3"), ("Link", "next"), ("X-Next-Page-Token", "next"),
])
def test_response_bounds_and_freshness(wire, header, value):
    wire.headers[header] = value
    assert wire.run() is None
    assert len(wire.calls) == wire.closed == 1


def test_ambiguous_response_and_private_errors_are_silent(wire, capsys):
    wire.payload = b'{"id":"bad",' + json.dumps(ACCOUNT).encode()[1:]
    assert wire.run() is None
    assert len(wire.calls) == 1
    wire.read = lambda limit: (_ for _ in ()).throw(OSError(PROVIDER["secret"]))
    assert wire.run() is None
    assert len(wire.calls) == wire.closed == 2
    assert not any(capsys.readouterr())
