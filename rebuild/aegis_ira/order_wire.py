"""Regular-session Roth order HTTP, exercised only at an in-process simulated endpoint."""
from dataclasses import dataclass, field
from http.client import HTTPConnection
import re
from typing import Callable
from uuid import UUID

from . import broker, daily_fees, guard
from .guard_journal import Intent, _require


class _Encoder(HTTPConnection):
    """Use the standard request builder without a socket or a lazy connect path."""

    def __init__(self):
        super().__init__("orders.invalid")
        self.auto_open = 0
        self.data = bytearray()

    def connect(self):
        raise PermissionError("No network in the Roth simulation")

    def send(self, data):
        self.data.extend(data)


def _request(intent: Intent, method: str) -> bytes:
    _require(method in ("GET", "POST"))
    headers = {
        "APCA-API-KEY-ID": "simulation-only",
        "APCA-API-SECRET-KEY": "simulation-only",
        "Accept": "application/json",
        "Connection": "close",
    }
    if method == "POST":
        path = "/v2/orders"
        headers["Content-Type"] = "application/json"
        body = broker.payload(intent)
    else:
        path = "/v2/orders:by_client_order_id?client_order_id=" + broker.client_id(intent)
        body = None
    encoder = _Encoder()
    encoder.request(method, path, body, headers)
    return bytes(encoder.data)


@dataclass(frozen=True)
class Absent:
    """Only the simulator has this evidence. No HTTP response implies absence."""
    account: UUID
    client: str


class Fee(guard.Record):
    order: UUID
    quantity: guard.Shares
    amount: guard.Money


@dataclass(frozen=True)
class Reply:
    http: bytes = field(repr=False)
    fee: Fee | None = None  # Separate simulated posting, outside the HTTP response.
    accrual: daily_fees.Accrual | None = None


def _body(raw: bytes) -> bytes:
    """One fixed-length response. Disallow mixed framing, folding and trailing bytes."""
    _require(type(raw) is bytes and 0 < len(raw) <= 8192 + 65536)
    head, delimiter, body = raw.partition(b"\r\n\r\n")
    status, *lines = head.split(b"\r\n")
    _require(re.fullmatch(rb"HTTP/1\.1 200 [ -~]*", status))
    if not delimiter or len(head) + 4 > 8192 or not 0 < len(body) <= 65536:
        raise broker.Malformed(raw)
    fields = {}
    for line in lines:
        match = re.fullmatch(rb"([A-Za-z0-9-]+):([ -~]*)", line)
        if not match or match[1].lower() in fields:
            raise broker.Malformed(raw)
        fields[match[1].lower()] = match[2].strip()
    if (b"transfer-encoding" in fields or b"content-encoding" in fields
            or fields.get(b"content-length") != str(len(body)).encode("ascii")
            or not re.fullmatch(rb"application/json(?:; *charset=utf-8)?",
                                fields.get(b"content-type", b"").lower())):
        raise broker.Malformed(raw)
    return body


def _decode(intent, reply, *, daily=False):
    _require(type(reply) is Reply)
    body = _body(reply.http)
    fee = reply.fee
    try:
        _require(fee is None if daily else reply.accrual is None)
        if fee is not None:
            _require(type(fee) is Fee)
            fee = Fee.model_validate(fee)
        seen = broker.decode(intent, body, fees={fee.order: fee.amount} if fee else None, require_fee=True)
        if fee is not None:
            _require(fee.order == seen.broker and fee.quantity == seen.quantity > 0)
        if reply.accrual is not None:
            _require(type(reply.accrual) is daily_fees.Accrual)
            row = daily_fees.Accrual.model_validate(reply.accrual)
            _require(row.account == intent.account and row.opening == intent.opening
                     and row.order == seen.broker and row.quantity == seen.quantity > 0)
            seen = seen.model_copy(update={"daily": row.charges, "fee": row.amount})
            seen.receipt(intent)
        return seen
    except ValueError:
        raise broker.Malformed(body) from None


@dataclass(frozen=True)
class SimulatedOrders:
    account: UUID
    exchange: Callable[[bytes], Reply | Absent] = field(repr=False)
    daily: bool = False
    prepared: tuple[tuple[Intent, bytes], ...] | None = field(default=None, repr=False)

    def __post_init__(self):
        _require(type(self.daily) is bool)
        _require(type(self.account) is UUID and self.account.int and callable(self.exchange))

    def _read(self, intent: Intent, method: str, *, before_post=None):
        from .dispatch import _Handoff

        _require(type(intent) is Intent and intent.account == self.account)
        if method == "POST":
            _require(type(before_post) is _Handoff and before_post.command == intent
                     and before_post.sent is None)
        else:
            _require(method == "GET" and before_post is None)
        exchange = self.exchange
        request = _request(intent, method)
        if before_post is not None:
            if self.prepared is not None:
                _require((intent, request) in self.prepared)
            before_post()  # Keep the proof outside transport exception handling.
        try:
            reply = exchange(request)
        except broker.Malformed:
            # Preserve contradictory portfolio evidence as a durable incident.
            raise
        except Exception:
            raise ValueError("Unconfirmed simulated exchange") from None
        if type(reply) is Absent:
            _require(method == "GET" and type(reply.account) is UUID and type(reply.client) is str
                     and reply.account == self.account
                     and reply.client == broker.client_id(intent))
            return None
        return _decode(intent, reply, daily=self.daily)
