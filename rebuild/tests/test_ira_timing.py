"""Synthetic, route-specific 5.26 and 5.29 transports. No live network, credentials or account."""
from collections import Counter
from copy import deepcopy
from datetime import UTC, datetime
import gzip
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


class DirectoryWire(Wire):
    """One prepared synthetic connection with independent request, read and validation durations."""

    def __init__(self, sample):
        super().__init__()
        self.case = sample
        self.pending, self.sock = self.sock, None
        self.pending.fileno.return_value = 1
        self.auto_open = 1
        self.handshakes = 0
        self.ms = [100, 200, 300, 400, 500, 600, 700, 800]
        self.adjust = lambda phase: None
        self.raw = json.dumps(sample.batches[0][_DIRECTORY]).encode()
        self.bodies = [None, self.raw, gzip.compress(self.raw)]
        self.per_request[3] = {"Content-Encoding": "gzip"}
        self.reads = []

    def advance(self, phase):
        self.case.elapsed += self.ms[phase] * 1_000_000 + 1
        self.adjust(phase)

    def connect(self):
        self.handshakes += 1
        self.sock = self.pending
        self.advance(0)

    def request(self, method, path, *, headers):
        assert not self.auto_open and self.sock is self.pending and self.handshakes == 1
        super().request(method, path, headers=headers)

    def getresponse(self):
        if len(self.paths) > 1:
            self.advance(2 if len(self.paths) == 2 else 5)
        return self

    def read(self, size):
        self.reads.append(size)
        n = len(self.paths)
        self.advance({1: 1, 2: 3, 3: 6}[n])
        raw = json.dumps(self.case.first).encode() if n == 1 else self.bodies[n - 1]
        return raw[:size]

    def probe(self):
        return timing.directory_probe(DUMMY, NUMBER, self.case.model)

    def rejected(self):
        with pytest.raises(ValueError, match="^Roth directory observation blocked$") as error:
            self.probe()
        assert error.value.__context__ is error.value.__cause__ is None


@pytest.fixture
def directory_wire(sample, monkeypatch):
    sample.now = _ms("2026-12-31T21:47:00Z")
    sample.model.update(close="2026-12-31", next="2027-01-04", deadline=sample.now + 65_000)
    for mark in sample.model["marks"]:
        mark["session"] = sample.model["close"]
    wire = DirectoryWire(sample)
    verify = timing._directory

    def validate(rows, targets):
        result = verify(rows, targets)
        wire.advance(4 if len(wire.paths) == 2 else 7)
        return result

    monkeypatch.setattr(timing, "_directory", validate)
    monkeypatch.setattr(observer, "HTTPSConnection", lambda *a, **k: Wire.connect(wire, *a, **k))
    yield wire
    assert wire.opened == wire.handshakes == wire.closed <= 1
    assert [p for _, p, _ in wire.paths] == [_ACCOUNT, _DIRECTORY, _DIRECTORY][:len(wire.paths)]
    assert wire.reads == [observer._LIMIT + 1, 10_000_000, 10_000_000][:len(wire.reads)]
    for host, timeout, check, verify in wire.options:
        assert host == "api.alpaca.markets" and 0 < timeout <= 8 and check and verify == ssl.CERT_REQUIRED
    for i, (method, _, headers) in enumerate(wire.paths):
        expected = {"APCA-API-KEY-ID": DUMMY["key"], "APCA-API-SECRET-KEY": DUMMY["secret"]}
        if i:
            expected["Accept-Encoding"] = ("identity", "gzip")[i - 1]
        assert method == "GET" and headers == expected


@pytest.mark.parametrize("encoding", ["gzip", "identity", None])
def test_directory_exact_wire_summary_including_negative_observation(directory_wire, encoding):
    w = directory_wire
    if encoding != "gzip":
        w.bodies[2] = w.raw
        w.per_request[3] = {"Content-Encoding": encoding} if encoding else {}
    result = w.probe()
    expected = dict(calls=3, assets=2, rows1=3, rows2=3, gzip=encoding == "gzip", setup_ms=101,
                    account_ms=201, headers1_ms=301, body1_ms=401, validate1_ms=501, headers2_ms=601,
                    body2_ms=701, validate2_ms=801, bytes1=len(w.raw), bytes2=len(w.bodies[2]),
                    decoded2=len(w.raw), total_ms=3601)
    assert list(result.items()) == list(expected.items()) and type(result["gzip"]) is bool
    assert len(w.paths) == 3


def test_directory_exact_size_and_content_length(directory_wire):
    w = directory_wire
    w.bodies[1] = w.raw.ljust(9_999_999)
    w.bodies[2] = gzip.compress(w.bodies[1])

    def lengths(phase):
        if phase in (2, 5):
            w.chunked = False
            w.headers = {"Content-Type": "application/json", "Content-Length": str(len(w.bodies[len(w.paths) - 1]))}

    w.adjust = lengths
    result = w.probe()
    assert result["bytes1"] == result["decoded2"] == 9_999_999 and result["bytes2"] < 9_999_999


def test_directory_bounded_inflate_even_before_length_check(directory_wire, monkeypatch):
    factory = timing.zlib.decompressobj
    limits = []

    class Decoder:
        def __init__(self, mode):
            self.inner = factory(mode)

        def decompress(self, raw, max_length=0):
            limits.append(max_length)
            return self.inner.decompress(raw, max_length)

        def __getattr__(self, key):
            return getattr(self.inner, key)

    monkeypatch.setattr(timing.zlib, "decompressobj", Decoder)
    assert directory_wire.probe()["gzip"] is True
    assert limits == [10_000_000]


def test_directory_first_selection_must_be_complete_before_second_read(directory_wire):
    directory_wire.bodies[1] = json.dumps(json.loads(directory_wire.raw)[1:]).encode()
    directory_wire.rejected()
    assert len(directory_wire.paths) == 2


@pytest.mark.parametrize("bad", [
    {"Content-Encoding": "gzip, identity"}, {"Content-Encoding": "br"}, {"Content-Encoding": "gzip, gzip"},
    {"Content-Length": "10"}, {"Transfer-Encoding": "chunked, chunked"}, {"Transfer-Encoding": "identity"},
    {"Content-Type": "application/json, application/json"}, {"Trailer": "Digest"},
    {"Content-Type": "application/json;\r\n charset=UTF-8"},
    {"Next-Page-Token": "PRIVATE"}, {"Content-Range": "PRIVATE"}, {"Link": "PRIVATE"}, {"Location": "PRIVATE"},
    {"Date": "Thu, 31 Dec 2026 21:40:00 GMT"}, {"Date": "PRIVATE"},
])
def test_directory_ambiguous_headers_never_read_body(directory_wire, bad):
    directory_wire.per_request[3].update(bad)
    directory_wire.rejected()
    assert len(directory_wire.reads) == 2


@pytest.mark.parametrize("mode", ["encoding", "redirect", "closed", "length", "incomplete", "disconnected"])
def test_directory_aborts_on_invalid_first_response(directory_wire, mode):
    w = directory_wire

    def alter(phase):
        if phase == 2:
            if mode == "encoding":
                w.per_request[2] = {"Content-Encoding": "gzip"}
                w.bodies[1] = gzip.compress(w.raw)
            if mode == "redirect":
                w.status = 302
            if mode == "closed":
                w.will_close = True
            if mode == "length":
                w.chunked = False
                w.headers = {"Content-Type": "application/json", "Content-Length": str(len(w.raw) + 1)}
            if mode == "incomplete":
                w.isclosed.return_value = False
            if mode == "disconnected":
                w.sock = None

    w.adjust = alter
    w.rejected()
    assert len(w.paths) == 2


@pytest.mark.parametrize("mode", ["truncated", "trailing", "members", "checksum", "expanded", "wire", "plain",
                                  "secret", "duplicate", "nan", "count", "identity", "untradable"])
def test_directory_strict_bounded_decode_and_second_selection(directory_wire, mode):
    w = directory_wire
    raw = w.bodies[2]
    if mode == "truncated":
        raw = raw[:-1]
    elif mode == "trailing":
        raw += b"\0"
    elif mode == "members":
        raw += gzip.compress(b"")
    elif mode == "checksum":
        raw = raw[:-1] + bytes([raw[-1] ^ 1])
    elif mode == "expanded":
        raw = gzip.compress(w.raw.ljust(10_000_000))
    elif mode == "wire":
        raw = w.raw.ljust(10_000_000)
        w.per_request[3] = {}
    elif mode == "plain":
        raw = w.raw
    elif mode in ("secret", "duplicate", "nan"):
        extra = {"secret": b'"name":"dummyOnly!",', "duplicate": b'"symbol":"ABCDEFG",', "nan": b'"n":NaN,'}
        raw = gzip.compress(w.raw.replace(b"{", b"{" + extra[mode], 1))
    else:
        rows = json.loads(w.raw)
        if mode == "count":
            rows.pop()
        elif mode == "identity":
            rows[1]["id"] = str(UUID(int=777))
        else:
            rows[1]["tradable"] = False
        raw = gzip.compress(json.dumps(rows).encode())
    w.bodies[2] = raw
    w.rejected()
    assert len(w.paths) == 3


@pytest.mark.parametrize("change", [{"account_number": "OTHER001"}, {"ira_type": "traditional"}])
def test_directory_conflict_survives_close_failure(directory_wire, monkeypatch, change):
    def broken():
        Wire.close(directory_wire)
        raise OSError("PRIVATE")

    monkeypatch.setattr(directory_wire, "close", broken)
    directory_wire.case.first.update(change)
    assert directory_wire.probe() == {"conflict": True}
    assert len(directory_wire.paths) == 1


@pytest.mark.parametrize("change", [{"equity": "9999"}, {"pending_transfer_in": "2"}, {"accrued_fees": None},
                                    {"short_market_value": "1"}, {"buying_power": "10"}, {"trading_blocked": True}])
def test_directory_first_account_guard(directory_wire, change):
    directory_wire.case.first.update(change)
    directory_wire.rejected()
    assert len(directory_wire.paths) == 1


@pytest.mark.parametrize("stamp", ["2026-12-31T21:46:59.999Z", "2027-01-01T08:00:00Z"])
def test_directory_exclusive_window_before_connect(directory_wire, stamp):
    case = directory_wire.case
    case.now = _ms(stamp)
    case.model["deadline"] = case.now + 65_000
    directory_wire.rejected()
    assert not directory_wire.handshakes


@pytest.mark.parametrize("change", [{"close": "2026-12-30"}, {"next": "2027-01-05"},
                                    {"marks": []}, {"receipt": "0" * 64}, {"unexpected": True}])
def test_directory_independent_pinned_close(directory_wire, change):
    directory_wire.case.model.update(change)
    directory_wire.rejected()
    assert not directory_wire.handshakes


@pytest.mark.parametrize("case,requests", [("expiry", 0), ("drift", 1), ("changed", 2), ("stalled", 2),
                                         ("midnight", 2), ("minute", 3), ("slow_wall", 2)])
def test_directory_time_and_model_guards_between_every_phase(directory_wire, case, requests):
    w = directory_wire
    s = w.case
    if case == "expiry":
        s.model["deadline"] = s.now + 100
    if case == "midnight":
        s.now = _ms("2027-01-01T07:59:58.500Z")
        s.model["deadline"] = s.now + 65_000
    if case == "minute":
        w.ms[-1] += 56_400
    if case == "slow_wall":
        s.model["deadline"] = s.now + 1500

    def modify(phase):
        if case == "drift" and phase == 1:
            s.offset += 3_000_000_000
        if case == "changed" and phase == 4:
            s.model["receipt"] = "d" * 64
        if case == "stalled" and phase == 3:
            s.elapsed -= w.ms[phase] * 1_000_000 + 1
        if case == "slow_wall" and phase == 4:
            s.offset -= 250_000_000

    w.adjust = modify
    w.rejected()
    assert len(w.paths) == requests
