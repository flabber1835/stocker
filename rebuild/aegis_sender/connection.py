"""Disarmed Alpaca order transport. No network factory, credential source or live writer."""
from contextlib import ExitStack, contextmanager
from datetime import datetime
from http.client import HTTPSConnection
import ssl
from threading import Lock
from time import monotonic_ns
from uuid import UUID

from aegis_ira import broker, guard, order_wire

from . import sender


_HOST = "api.alpaca.markets"
_LIMIT = 8192 + 65536
_TIMEOUT = 5


class _Client(HTTPSConnection):
    def __init__(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.set_alpn_protocols(["http/1.1"])
        super().__init__(_HOST, 443, timeout=_TIMEOUT, context=context)
        self.auto_open = 0

    def connect(self):
        # Tests replace this method with a memory stream. No runtime toggle.
        raise PermissionError("Roth order connection disabled")


def _packet(method, path, body):
    encoder = order_wire._Encoder()
    headers = {
        "Host": _HOST,
        "Connection": "close",
        "Accept-Encoding": "identity",
        "Accept": "application/json",
        "APCA-API-KEY-ID": "simulation-only",
        "APCA-API-SECRET-KEY": "simulation-only",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    encoder.request(method, path, body, headers)
    return bytes(encoder.data)


def _frame(stream, start, data):
    # Request connection close. Require the entire response and EOF under one budget.
    last = start
    while len(data) <= _LIMIT:
        tick = monotonic_ns()
        remaining = _TIMEOUT * 1_000_000_000 - (tick - start)
        sender._check(last <= tick and remaining > 0)
        stream.settimeout(remaining / 1_000_000_000)
        chunk = stream.recv(min(8192, _LIMIT + 1 - len(data)))
        sender._check(type(chunk) is bytes)
        last = tick
        if not chunk:
            sender._check(last <= monotonic_ns() < start + _TIMEOUT * 1_000_000_000)
            return bytes(data)
        data.extend(chunk)
    raise ValueError("Oversized response")


def _reply(stream, start):
    return 200, "application/json", order_wire._body(_frame(stream, start, bytearray()))


def _once(client, expected, packet, account, approved, *, framed=False):
    stream = client.sock
    sender._check(stream is not None and stream.selected_alpn_protocol() in (None, "http/1.1"))
    stream.settimeout(_TIMEOUT)
    available = Lock()

    def exchange(method, path, body):
        # Never reconnect. Consume this connection even on a malformed call or a short write.
        sender._check(available.acquire(blocking=False))
        received = bytearray()
        try:
            sender._check(sender._verified(exchange, account, approved, expected[0])
                          and client.sock is stream and type(method) is str and type(path) is str
                          and (body is None or type(body) is bytes) and (method, path, body) == expected)
            start = monotonic_ns()
            stream.sendall(packet)
            result = _frame(stream, start, received) if framed else _reply(stream, start)
            client.close()
            return result
        except Exception:
            if received:
                # Preserve a possible pre-existing order even if EOF or close failed.
                raise broker.Malformed(bytes(received)) from None
            raise ValueError("Unconfirmed order exchange") from None

    return exchange


@contextmanager
def _opened():
    client = _Client()
    try:
        client.connect()
        yield client
    finally:
        try:
            client.close()
        except Exception:
            # A successful exchange closed inside _once. Preserve the original refusal or uncertainty.
            pass


@contextmanager
def prepared(plan: guard.Plan, stage: str, *, cutoff: datetime, account: UUID, approved: str, method: str):
    """Prepare one exact exercise request before the existing durable sender is invoked."""
    with ExitStack() as stack:
        try:
            sender._check(type(account) is UUID and account.int and type(approved) is str
                          and type(method) is str and method in ("GET", "POST"))
            cmd, payload, pin = sender._instruction(guard.Plan.model_validate(plan), stage, cutoff)
            sender._check(account == cmd.account and pin == approved)
            if method == "POST":
                expected = method, "/v2/orders", payload
            else:
                expected = method, "/v2/orders:by_client_order_id?client_order_id=" + broker.client_id(cmd), None
            packet = _packet(*expected)
            client = stack.enter_context(_opened())
            channel = sender.Channel(account, _once(client, expected, packet, account, pin), bound=(pin, method))
        except Exception:
            raise ValueError("Order channel unavailable") from None
        yield channel
