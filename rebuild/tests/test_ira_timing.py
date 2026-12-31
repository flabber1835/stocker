"""Synthetic, route-specific 5.26 transports. No live network, credentials or account."""
from collections import Counter
from copy import deepcopy
from datetime import UTC, datetime
import json
import socket
import ssl
from threading import Barrier
from uuid import UUID

import pytest

from aegis_ira import observer, timing
from test_ira_evidence import Fixture, _ms
from test_ira_observer import DUMMY, EQUITY, NUMBER, SNAPSHOT, Wire


_ACCOUNT, _CONFIG, _POSITIONS, _ORDERS = SNAPSHOT
_DIRECTORY = "/v2/assets?status=active&asset_class=us_equity"
_ACTIVITY = "/v2/account/activities?after=2026-12-30T20%3A59%3A59Z&page_size=100"
_CLOCK = "/v2/clock"
_BATCH = SNAPSHOT + [_ACTIVITY, _DIRECTORY]


class Connection(Wire):
    def __init__(self, sample):
        super().__init__()
        self.sample = sample
        self.handshakes = 0
        self.auto_open = 1
        self.pending, self.sock = self.sock, None
        self.pending.fileno.return_value = 1

    def connect(self):
        self.handshakes += 1
        assert not self.sample.paths and self.handshakes == 1
        if self is self.sample.connections[0]:
            self.sample.elapsed += self.sample.setup
        self.sock = self.pending

    def request(self, method, path, *, headers):
        s = self.sample
        if path in (_ACCOUNT, _CLOCK):
            assert len(s.finished) == len(s.paths)
        s.paths.append(path)
        assert not self.auto_open and self.sock is self.pending
        if len(s.paths) == 1:
            assert len(s.connections) == 6 and all(c.sock is c.pending for c in s.connections)
        super().request(method, path, headers=headers)
        self.index = len(self.paths) - 1

    def getresponse(self):
        if self.sample.modify:
            self.sample.modify(self, self.paths[-1][1])
        return self

    def read(self, size):
        s, path = self.sample, self.paths[-1][1]
        if path == _CLOCK:
            s.elapsed += s.delays[2]
            when = datetime.fromtimestamp(s.wall() // 1000 / 1_000_000, UTC)
            body = {"timestamp": when.isoformat(), **s.clock}
        else:
            if path == _DIRECTORY:
                assert size == 10_000_000
                s.elapsed += s.delays[self.index]
                s.offset += s.jump[self.index]
            body = s.batches[self.index][path]
        s.finished.append(path)
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return raw[:size]


class Sample(Fixture):
    def __init__(self):
        super().__init__()
        self.setup = 100_000_000
        self.delays = [800_000_000, 900_000_000, 200_000_001]
        self.offset = self.elapsed = 0
        self.jump = [0, 0]
        self.model["deadline"] = self.now + 65_000
        self.clock.pop("timestamp")
        self.connections, self.paths, self.finished = [], [], []
        self.modify = None
        self.batches = []
        rows = self.trading.rows
        for start in (0, 7):
            batch = dict(zip(SNAPSHOT, rows[start:start + 4], strict=True))
            batch[_ACTIVITY] = []
            batch[_DIRECTORY] = deepcopy(rows[4:6]) + [
                {"id": str(UUID(int=2)), "class": "us_equity", "status": "active", "symbol": "TEST.P$"}]
            self.batches.append(batch)

    def wall(self):
        return self.now * 1_000_000 + self.elapsed + self.offset

    def connect(self, host, **kwargs):
        connection = Connection(self)
        self.connections.append(connection)
        return Wire.connect(connection, host, **kwargs)

    def run(self):
        return timing.measure(DUMMY, NUMBER, self.model)

    def blocked(self):
        with pytest.raises(ValueError, match="^Roth timing observation blocked$") as exc:
            self.run()
        assert exc.value.__context__ is exc.value.__cause__ is None


@pytest.fixture(autouse=True)
def sample(monkeypatch, capsys):
    s = Sample()
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("Unexpected network"))
    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", lambda self: None)
    monkeypatch.setattr(observer, "HTTPSConnection", s.connect)
    monkeypatch.setattr(observer, "time_ns", s.wall)
    monkeypatch.setattr(timing, "monotonic_ns", lambda: s.elapsed)
    yield s
    assert len(s.connections) <= 6
    assert len(s.paths) <= 13 and Counter(s.paths) <= Counter(_BATCH * 2 + [_CLOCK])
    for wire in s.connections:
        assert wire.opened == wire.handshakes == 1
        # The mock returns itself as both response and connection.
        assert wire.closed == 1 + int(wire.will_close)
        for host, timeout, check, verify in wire.options:
            assert host == "api.alpaca.markets" and 0 < timeout <= 8 and check and verify == ssl.CERT_REQUIRED
        for method, _, headers in wire.paths:
            assert method == "GET"
            assert headers == {"APCA-API-KEY-ID": DUMMY["key"], "APCA-API-SECRET-KEY": DUMMY["secret"]}
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("missing", [(), ("pending_transfer_in",), ("pending_transfer_out",),
                                     ("pending_transfer_in", "pending_transfer_out")])
def test_complete_prepared_pair_exact_routes_and_only_timing_summary(sample, missing):
    for row in (sample.first, sample.last):
        for key in missing:
            del row[key]
    result = sample.run()
    expected = dict(calls=13, assets=2, rows1=3, rows2=3, setup_ms=100, first_ms=800, second_ms=900,
                    clock_ms=201, read_ms=1901, total_ms=2001, passed=True)
    assert list(result.items()) == list(expected.items()) and result["passed"] is True
    assert sample.paths[0] == sample.paths[6] == _ACCOUNT and sample.paths[12:] == [_CLOCK]
    assert Counter(sample.paths[:6]) == Counter(sample.paths[6:12]) == Counter(_BATCH)
    assert len(sample.connections) == 6 and len(sample.finished) == 13


@pytest.mark.parametrize(("delays", "read", "passed"), [
    ((800_000_000, 900_000_000, 300_000_000), 2000, True),
    ((800_000_000, 900_000_000, 300_000_001), 2001, False),
    ((1, 1, 1), 1, True),
    ((5_000_000_000, 1, 2), 5001, False),
    ((1, 1, 4_000_000_000), 4001, False),
])
def test_monotonic_ceiling_and_slow_reads_are_visible(sample, delays, read, passed):
    sample.delays = delays
    sample.setup = 2_000_000_001
    result = sample.run()
    assert result["passed"] is passed and result["read_ms"] == read
    assert result["setup_ms"] == 2001 and result["total_ms"] == (sample.setup + sum(delays) + 999999) // 1000000
    assert result["setup_ms"] + read - result["total_ms"] in (0, 1)
    parts = [result[k] for k in ("first_ms", "second_ms", "clock_ms")]
    assert min(parts) >= 1 and sum(parts) - 2 <= read <= sum(parts)


def test_count_first_connection_setup_and_validate_before_finishing(sample, monkeypatch):
    check = timing._clock
    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", lambda self: setattr(sample, "elapsed", 100_000_000))

    def validate(*args):
        check(*args)
        sample.elapsed += 50_000_000

    monkeypatch.setattr(timing, "_clock", validate)
    result = sample.run()
    assert result["setup_ms"] == 200 and result["first_ms"] == 800 and result["clock_ms"] == 251
    assert result["read_ms"] == 1951 and result["total_ms"] == 2151 and result["passed"] is True


@pytest.mark.parametrize("failure", [None, "tls", "missing", "closed", "shared", "changed"])
def test_six_parallel_handshakes_before_any_request(sample, monkeypatch, failure):
    barrier = Barrier(6, timeout=5)
    connect = Connection.connect

    def handshake(wire):
        connect(wire)
        barrier.wait()
        if wire is sample.connections[-1]:
            if failure == "tls":
                raise ssl.SSLError("PRIVATE")
            if failure == "missing":
                wire.sock = None
            if failure == "closed":
                wire.sock.fileno.return_value = -1
            if failure == "shared":
                wire.sock = sample.connections[0].sock
            if failure == "changed":
                sample.model["receipt"] = "d" * 64

    monkeypatch.setattr(Connection, "connect", handshake)
    if failure is None:
        assert sample.run()["calls"] == 13
    else:
        sample.blocked()
        assert sample.paths == []
    assert len(sample.connections) == 6


@pytest.mark.parametrize("reason", ["cutoff", "timeout", "deadline", "drift", "reverse", "zero"])
def test_recheck_limits_after_setup_before_transmitting_data(sample, monkeypatch, reason):
    if reason == "cutoff":
        sample.now = _ms("2026-12-31T20:57:59.900Z")
        sample.model["deadline"] = sample.now + 65_000
    elif reason == "timeout":
        sample.setup = 60_000_000_000
    elif reason == "deadline":
        sample.model["deadline"] = sample.now + 100
    elif reason in ("drift", "reverse"):
        wall = sample.wall
        shift = 3_000_000_000 if reason == "drift" else -200_000_000
        # Shift only the wall clock once the first handshake has completed.
        monkeypatch.setattr(observer, "time_ns", lambda: wall() + (shift if sample.elapsed else 0))
    else:
        sample.setup = 0
    sample.blocked()
    assert sample.paths == []


@pytest.mark.parametrize("target", [_ACCOUNT, _DIRECTORY, _ACTIVITY])
def test_no_reconnect_after_valid_response_closes_socket(sample, target):
    def closing(wire, path):
        if path == target:
            wire.will_close = True

    sample.modify = closing
    sample.blocked()
    assert len(sample.connections) == 6 and sample.paths.count(target) == 1
    assert _CLOCK not in sample.paths


@pytest.mark.parametrize(("index", "change"), [
    (0, {"account_number": "OTHER000"}), (0, {"ira_type": "traditional"}),
    (1, {"id": str(UUID(int=3))}), (1, {"account_number": "OTHER000"}), (1, {"account_type": "cash"}),
])
def test_identity_conflict_precedes_any_auxiliary_read(sample, index, change):
    sample.batches[index][_ACCOUNT].update(change)
    assert sample.run() == {"conflict": True}
    assert len(sample.paths) == 1 + 6 * index and sample.paths[-1] == _ACCOUNT


@pytest.mark.parametrize("conflict", [True, False])
def test_cleanup_error_preserves_only_observed_identity_conflict(sample, monkeypatch, conflict):
    def fail_close(wire):
        Wire.close(wire)
        raise OSError("PRIVATE")

    monkeypatch.setattr(Connection, "close", fail_close)
    if conflict:
        sample.last["account_number"] = "OTHER000"
        assert sample.run() == {"conflict": True}
        assert len(sample.paths) == 7
    else:
        sample.blocked()
        assert len(sample.paths) == 13


@pytest.mark.parametrize("change", [
    {"close": "2026-12-29"}, {"next": "2027-01-04"}, {"deadline": _ms("2026-12-31T14:33:00Z")},
    {"deadline": _ms("2026-12-31T14:34:05.001Z")}, {"extra": 0}, {"marks": []}, {"lineage": "0" * 64},
])
def test_invalid_reference_or_expiry_never_contacts_transport(sample, change):
    sample.model.update(change)
    sample.blocked()
    assert sample.paths == []


@pytest.mark.parametrize("stamp", ["2026-12-31T14:29:59.999Z", "2026-12-31T20:58:00Z", "2027-01-04T15:00:00Z"])
def test_only_authorized_regular_session_with_clearance(sample, stamp):
    sample.now = _ms(stamp)
    sample.model["deadline"] = sample.now + 65_000
    sample.blocked()
    assert not sample.paths


@pytest.mark.parametrize("change", [{"is_open": False}, {"next_close": "2026-12-31T20:59:00Z"},
                                    {"next_open": "2027-01-01T14:30:00Z"}, {"timestamp": "2026-12-31T14:32:59Z"},
                                    {"timestamp": "2026-12-31T14:33:05Z"}, {"timestamp": "untrusted"}])
def test_clock_is_current_and_matches_both_bells(sample, change):
    sample.clock.update(change)
    sample.blocked()
    assert sample.paths[-1] == _CLOCK


@pytest.mark.parametrize("jump", [[3_000_000_000, 0], [0, -1_000_000_000]])
def test_host_clock_drift_or_reversal(sample, jump):
    sample.jump = jump
    sample.blocked()


def test_late_response_expires_without_restart(sample):
    sample.model["deadline"] = sample.now + 1700
    sample.blocked()
    assert _CLOCK not in sample.paths


def test_stop_on_changed_pinned_input(sample):
    def modify(wire, path):
        if path == _CLOCK:
            sample.model["receipt"] = "d" * 64
    sample.modify = modify
    sample.blocked()


@pytest.mark.parametrize(("path", "change"), [
    (_ACCOUNT, {"pending_transfer_out": "1"}), (_ACCOUNT, {"intraday_adjustments": None}),
    (_ACCOUNT, {"pending_reg_taf_fees": "0.01"}), (_ACCOUNT, {"accrued_fees": None}),
    (_ACCOUNT, {"cash": "5", "equity": "5", "buying_power": "1"}),
    (_ACCOUNT, {"cash": "0", "equity": "0", "buying_power": "0"}),
    (_ACCOUNT, {"trading_blocked": True}), (_CONFIG, {"suspend_trade": True}),
    (_CONFIG, {"fractional_trading": False}), (_CONFIG, {"max_margin_multiplier": "2"}),
])
def test_unclean_or_restricted_cash_only_observations(sample, path, change):
    for batch in sample.batches:
        batch[path].update(change)
    sample.blocked()


@pytest.mark.parametrize("path", [_POSITIONS, _ORDERS, _ACTIVITY])
@pytest.mark.parametrize("index", [0, 1])
def test_position_open_order_or_activity_unusable_in_either_read(sample, index, path):
    sample.batches[index][path].append({"id": "a::b", "activity_type": "DIV", "net_amount": "0"})
    sample.blocked()


@pytest.mark.parametrize("path", [_ACCOUNT, _CONFIG])
def test_changed_pair_is_not_a_success(sample, path):
    sample.batches[1][path]["changed"] = True
    sample.blocked()


@pytest.mark.parametrize(("index", "change"), [
    (0, {"fractionable": False}), (0, {"tradable": 1}), (0, {"symbol": "OTHER"}), (1, {"status": "inactive"}),
    (1, {"id": str(UUID(int=9))}), (2, {"id": EQUITY}), (2, {"asset_id": EQUITY}),
    (2, {"asset_class": "crypto"}), (2, {"symbol": "abcdefg"}), (2, {"id": "bad"}),
    (2, {"symbol": "CHANGED"}),
])
def test_ambiguous_directory_or_changed_mapping(sample, index, change):
    sample.batches[1][_DIRECTORY][index].update(change)
    sample.blocked()


def test_full_selection_in_any_directory_order_with_content_length(sample):
    for n in range(19):
        uid, symbol = str(UUID(int=n + 100)), f"SYM{n}"
        sample.model["assets"].append({"id": uid, "symbol": symbol})
        sample.model["marks"].append(dict(asset_id=uid, symbol=symbol, session="2026-12-30", raw_close="10"))
        for batch in sample.batches:
            row = batch[_DIRECTORY][0]
            batch[_DIRECTORY].append(dict(row, id=uid, symbol=symbol))
    sample.batches[1][_DIRECTORY].reverse()
    for batch in sample.batches:
        batch[_DIRECTORY] = json.dumps(batch[_DIRECTORY]).encode()

    def length(wire, path):
        if path == _DIRECTORY:
            size = len(sample.batches[wire.index][path])
            wire.headers = {"Content-Type": "application/json", "Content-Length": str(size)}
    sample.modify = length
    result = sample.run()
    assert result["assets"] == 21 and result["rows1"] == result["rows2"] == 22


@pytest.mark.parametrize("mode", ["over-limit", "pagination", "redirect", "private", "unparseable", "exception"])
def test_no_retries_or_raw_failure_data(sample, mode):
    def reply(wire, path):
        if path == _DIRECTORY:
            if mode == "over-limit":
                wire.headers = {"Content-Type": "application/json", "Content-Length": "10000000"}
            elif mode == "pagination":
                wire.headers["X-Next-Page-Token"] = "PRIVATE"
            elif mode == "redirect":
                wire.status = 302
            elif mode == "private":
                sample.batches[0][_DIRECTORY] = DUMMY["secret"].encode()
            elif mode == "unparseable":
                sample.batches[0][_DIRECTORY] = b"PRIVATE"
            else:
                raise RuntimeError("PRIVATE")

    sample.modify = reply
    sample.blocked()
    assert sample.paths.count(_DIRECTORY) == 1 and _CLOCK not in sample.paths
