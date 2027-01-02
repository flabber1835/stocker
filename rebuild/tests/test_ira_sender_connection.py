"""One disarmed order over a fragmented memory stream. No network or keys."""
from datetime import timedelta
from decimal import Decimal
import ssl
from uuid import UUID

import psycopg
import pytest

from aegis_ira import broker, guard, guard_journal
from aegis_ira.guard_exercise import sample
from aegis_sender import connection, ledger, sender
from stocker_batch.postgres import canonical_json
from test_ira_sender import (CLIENT, CUTOFF, EVIDENCE, FILLED, GET, NOW, PLAN, POST, WIRE, _check, _initialize,
                             _lookup, _submit, db, simulated_time)


def _reply(body=FILLED[2]):
    return (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: "
            + str(len(body)).encode() + b"\r\n\r\n" + body)


class Stream:
    def __init__(self):
        self.writes = []
        self.reply = _reply()
        self.closed = False
        self.fault = None

    def selected_alpn_protocol(self):
        return "http/1.1"

    def settimeout(self, seconds):
        assert 0 < seconds < float("inf")

    def sendall(self, data):
        assert not self.closed and type(data) is bytes
        if self.fault == "partial":
            self.writes.append(data[:17])
            raise BrokenPipeError("private details")
        self.writes.append(data)

    def recv(self, n):
        assert not self.closed and n > 0
        if self.fault == "lost":
            raise TimeoutError("private details")
        n = min(n, 17)
        chunk, self.reply = self.reply[:n], self.reply[n:]
        return chunk

    def close(self):
        self.closed = True
        if self.fault == "close":
            raise OSError("private details")


@pytest.fixture
def streams(monkeypatch):
    opened = []

    def connect(client):
        assert (client.host, client.port, client.auto_open) == ("api.alpaca.markets", 443, 0)
        assert client._context.check_hostname and client._context.verify_mode == ssl.CERT_REQUIRED
        client.sock = Stream()
        opened.append(client.sock)

    monkeypatch.setattr(connection._Client, "connect", connect)
    yield opened
    assert all(s.closed for s in opened)


def _prepare(pin, method="POST", *, plan=PLAN, stage="buy", account=PLAN.account, cutoff=CUTOFF):
    return connection.prepared(plan, stage, cutoff=cutoff, account=account, approved=pin, method=method)


def _exact(stream, request):
    method, path, body = request
    raw, = stream.writes
    header, sent = raw.split(b"\r\n\r\n", 1)
    first, *fields = header.decode("ascii").split("\r\n")
    assert first == f"{method} {path} HTTP/1.1" and sent == (body or b"")
    expected = {"host": "api.alpaca.markets", "connection": "close", "accept": "application/json",
                "accept-encoding": "identity", "apca-api-key-id": "simulation-only",
                "apca-api-secret-key": "simulation-only"}
    if body is not None:
        expected.update({"content-type": "application/json", "content-length": str(len(body))})
    assert len(fields) == len(expected)
    assert {k.lower(): v for k, v in (line.split(": ", 1) for line in fields)} == expected


def test_connection_is_disabled_without_the_memory_fixture():
    with pytest.raises(ValueError), _prepare(sender.seal(PLAN, "buy", CUTOFF)):
        pytest.fail("Unexpected channel")


def test_prepare_checks_identity_before_connecting(streams):
    pin = sender.seal(PLAN, "buy", CUTOFF)
    for change in (dict(account=UUID(int=91)), dict(method="DELETE"), dict(stage="sell"),
                   dict(cutoff=CUTOFF + timedelta(microseconds=1)), dict(pin="f" * 64)):
        with pytest.raises(ValueError), _prepare(**({"pin": pin} | change)):
            pytest.fail("Unexpected channel")
    assert not streams


@pytest.mark.parametrize("method,wrong", [
    ("POST", GET), ("POST", ("POST", POST[1], POST[2] + b" ")),
    ("GET", POST), ("GET", ("GET", GET[1] + "x", None)), ("GET", ("GET", GET[1], b"")),
])
def test_invalid_request_consumes_channel_without_writing(streams, method, wrong):
    with _prepare(sender.seal(PLAN, "buy", CUTOFF), method) as channel:
        with pytest.raises(ValueError):
            channel.exchange(*wrong)
        with pytest.raises(ValueError):
            channel.exchange(*(GET if method == "GET" else POST))
    assert len(streams) == 1 and not streams[0].writes


def test_prepared_channel_cannot_override_stop_deadline_method_or_approval(db, streams):
    pin = _initialize(db)
    with _prepare(pin, "GET") as lookup:
        _check(_submit(db, lookup), "held")
    other = CUTOFF + timedelta(microseconds=1)
    with _prepare(sender.seal(PLAN, "buy", other), cutoff=other) as revised:
        _check(_submit(db, revised), "held")
    with _prepare(pin) as channel:
        stale = NOW - guard.EVIDENCE_AGE - timedelta(microseconds=1)
        _check(_submit(db, channel, evidence=EVIDENCE.model_copy(update={"observed": stale})), "held")
        _check(_submit(db, channel, now=CUTOFF), "held")
        ledger.stop(db, PLAN.account)
        _check(_submit(db, channel), "unknown")
    assert db.execute("SELECT client, marked_at FROM roth_sender.gate").fetchone() == (None, None)
    assert len(streams) == 3 and not any(s.writes for s in streams)


def test_verified_sender_still_checks_exact_request_bytes(db, streams, monkeypatch):
    pin = _initialize(db)
    original = connection._once

    def different(client, expected, packet, account, approved):
        verb, path, body = expected
        return original(client, (verb, path, body + b" "), packet, account, approved)

    monkeypatch.setattr(connection, "_once", different)
    with _prepare(pin) as channel:
        _check(_submit(db, channel), "unknown")
    assert ledger.check_lookup(db, PLAN.account, pin, CLIENT) == NOW
    assert not streams[0].writes


def test_post_and_lookup_have_distinct_single_use_requests(db, streams):
    pin = _initialize(db)
    with _prepare(pin) as post:
        seen = _check(_submit(db, post), "observed")
        with pytest.raises(ValueError):
            post.exchange(*POST)
    with _prepare(pin, "GET") as lookup:
        assert _check(_lookup(db, lookup), "observed").broker == seen.broker
    with pytest.raises(ValueError):
        lookup.exchange(*GET)
    purchase, query = streams
    _exact(purchase, POST)
    _exact(query, GET)


@pytest.mark.parametrize("fault", ["partial", "lost", "close"])
def test_interruption_survives_reconnect_as_lookup_only(db, disposable_database, streams, fault):
    pin = _initialize(db)
    with _prepare(pin) as channel:
        streams[-1].fault = fault
        result = _submit(db, channel)
        _check(result, "unknown")
        assert "private" not in repr(result)
        with pytest.raises(ValueError):
            channel.exchange(*POST)
    db.close()
    with psycopg.connect(disposable_database, autocommit=True) as reopened:
        assert ledger.check_lookup(reopened, PLAN.account, pin, CLIENT) == NOW
        with _prepare(pin, "GET") as missing:
            streams[-1].reply = _reply().replace(b"200 OK", b"404 Not Found")
            _check(_lookup(reopened, missing), "unknown")
        with _prepare(pin) as fresh:
            _check(_submit(reopened, fresh), "unknown")
        ledger.stop(reopened, PLAN.account)
        with _prepare(pin, "GET") as late:
            assert _check(_lookup(reopened, late), "observed").status == "filled"
    first, missing, repeat, last = streams
    if fault != "partial":
        _exact(first, POST)
    else:
        assert first.writes == [b"POST /v2/orders H"]
    assert not repeat.writes
    _exact(missing, GET)
    _exact(last, GET)


@pytest.mark.parametrize("reply", [
    _reply().replace(b"200 OK", b"307 Redirect\r\nLocation: https://example.invalid/"),
    _reply().replace(b"HTTP/1.1", b"HTTP/1.0"), _reply().replace(b"application/json", b"text/plain"),
    _reply().replace(b"Content-Length:", b"Transfer-Encoding: chunked\r\nContent-Length:"),
    _reply().replace(b"Content-Length:", b"content-length: 1\r\nContent-Length:"),
    _reply().replace(b"Content-Length:", b"Content-Encoding: gzip\r\nContent-Length:"),
    _reply().replace(b"Content-Length:", b"X-Other:"), _reply()[:-1], _reply() + b"x", _reply(b"{"),
    _reply(FILLED[2] + b" " * (8192 + 65536)),
    _reply(canonical_json(dict(WIRE, account_id=str(UUID(int=91))))),
], ids=["redirect", "version", "media", "transfer", "duplicate", "compressed", "no-length",
        "short", "trailing", "bad-json", "oversized", "account"])
def test_bad_reply_never_releases_attempt_or_redirects(db, streams, reply):
    pin = _initialize(db)
    with _prepare(pin) as channel:
        streams[-1].reply = reply
        _check(_submit(db, channel), "unknown")
    assert ledger.check_lookup(db, PLAN.account, pin, CLIENT) == NOW
    assert len(streams) == 1
    _exact(streams[0], POST)


@pytest.mark.parametrize("method,request_bytes", [("GET", GET), ("POST", POST)])
def test_exact_packet_alone_cannot_write(streams, method, request_bytes):
    with _prepare(sender.seal(PLAN, "buy", CUTOFF), method) as channel:
        with pytest.raises(ValueError):
            channel.exchange(*request_bytes)
    assert not streams[0].writes


@pytest.mark.parametrize("fault", ["partial", "lost", "unused"])
def test_cleanup_failure_preserves_the_first_outcome(db, streams, fault):
    pin = _initialize(db)
    with _prepare(pin) as channel:
        stream = streams[-1]

        def close():
            stream.closed = True
            raise OSError("private details")

        stream.close = close
        stream.fault = fault
        result = _submit(db, channel, now=CUTOFF if fault == "unused" else NOW)
    _check(result, "held" if fault == "unused" else "unknown")
    assert len(stream.writes) == int(fault != "unused")


def test_fragmented_reply_shares_one_timeout(db, streams, monkeypatch):
    pin = _initialize(db)
    ticks = iter([0, 0, 2_500_000_000, 5_000_000_000])
    monkeypatch.setattr(connection, "monotonic_ns", lambda: next(ticks, 5_000_000_000))
    with _prepare(pin) as channel:
        _check(_submit(db, channel), "unknown")
    assert streams[0].reply == _reply()[34:]
    _exact(streams[0], POST)
    assert ledger.check_lookup(db, PLAN.account, pin, CLIENT) == NOW


def test_fractional_sale_body_is_a_quantity(db, streams):
    plan, evidence, now = sample("sale")
    quantity = Decimal("99.123456789")
    lines = tuple(line.model_copy(update=dict(start=quantity, sell=quantity) if line.sell else dict(buy=Decimal(0)))
                  for line in plan.lines)
    plan = plan.model_copy(update=dict(lines=lines, reuse_posted=False))
    inventory = tuple(h.model_copy(update={"position": quantity}) if h.position else h for h in evidence.inventory)
    evidence = evidence.model_copy(update=dict(plan_hash=guard.fingerprint(plan), inventory=inventory))
    command, = guard_journal._intents(plan, evidence.plan_hash, "sell")
    pin = _initialize(db, plan, "sell")
    with _prepare(pin, plan=plan, stage="sell") as channel:
        streams[-1].reply = _reply(b"{}")
        _check(_submit(db, channel, plan=plan, evidence=evidence, now=now), "unknown")
    request = dict(symbol="BIL", side="sell", qty=str(quantity), type="market", time_in_force="day",
                   extended_hours=False, client_order_id=broker.client_id(command))
    _exact(streams[0], ("POST", POST[1], canonical_json(request)))
