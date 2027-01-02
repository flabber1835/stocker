"""Roth DAY order codec. No key, origin, HTTP library, or live transport."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_EVEN, localcontext
from hashlib import sha256
import json
import re
from typing import Callable, Literal
from uuid import UUID

from pydantic import Field, model_validator

from stocker_batch.json_fields import unique_keys
from stocker_batch.paper_orders import valid_paper_symbol
from stocker_batch.postgres import canonical_json

from .daily_fees import Charges
from .guard import Money, OffsetNs, Record, Shares, fill_time, fixed
from .guard_journal import Intent, Receipt, _require


Transport = Callable[[str, str, bytes | None], tuple[int, bytes]]
_OPEN = {"new", "pending_new", "accepted", "pending_cancel"}
_CANCEL = {"canceled", "expired"}
_TERMINAL = _CANCEL | {"filled", "rejected"}

# The order codec verifies identity, decimal amounts, lifecycle and duplicate keys.
# Admit only the ordinary retail equity fields, including nullable legacy fields.
_EMPTY = {"broker_reason", "event_outcome", "group_id", "group_role", "hwm", "ratio_qty", "source", "subtag"}
_FIELDS = _EMPTY | {
    "account_id", "asset_class", "asset_id", "canceled_at", "client_order_id", "created_at", "currency",
    "expired_at", "expires_at", "extended_hours", "failed_at", "filled_at", "filled_avg_price", "filled_qty",
    "id", "legs", "limit_price", "notional", "order_class", "order_id", "order_type", "origin",
    "position_intent", "qty", "replaced_at", "replaced_by", "replaces", "side", "status", "stop_price",
    "submitted_at", "symbol", "time_in_force", "trail_percent", "trail_price", "type", "updated_at",
}


class Malformed(ValueError):
    """Bounded fingerprint of a rejected response, never a copy of untrusted bytes."""

    def __init__(self, raw):
        self.digest = sha256(raw if type(raw) is bytes else b"non-byte response").hexdigest()
        super().__init__("Unverified Roth order response")


def live(*args, **kwargs):
    raise PermissionError("LIVE transport is unavailable in this release")


def client_id(intent: Intent) -> str:
    _require(type(intent) is Intent and intent.side in ("buy", "sell")
             and intent.account.int and intent.asset.int and valid_paper_symbol(intent.symbol))
    identity = f"roth/5.12/{intent.account}/{intent.opening}/{intent.asset}/{intent.side}"
    return "R512-" + sha256(identity.encode("ascii")).hexdigest()[:43]


def payload(intent: Intent) -> bytes:
    data = dict(symbol=intent.symbol, client_order_id=client_id(intent), side=intent.side,
                type="market", time_in_force="day", extended_hours=False)
    if intent.side == "buy":
        _require(fixed(intent.size, 2) >= 1)
        data["notional"] = format(intent.size, ".2f")
    else:
        _require(0 < fixed(intent.size, 9) < 10**10)
        data["qty"] = format(intent.size, ".9f")
    return canonical_json(data)


def _number(raw):
    _require(type(raw) is str and re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,18})?", raw))
    return Decimal(raw)


def _invalid(_):
    raise ValueError("invalid JSON")


def _exact(pair):
    _require(type(pair) is tuple and len(pair) == 2 and type(pair[0]) is datetime
             and pair[0].utcoffset() == timedelta(0) and type(pair[1]) is int and -999 <= pair[1] <= 0)


class Partial(Record):
    """Cumulative prefix of a simulated order, observed before the next increase."""
    quantity: Shares
    price: Decimal = Field(gt=0, lt=10**16, decimal_places=18, allow_inf_nan=False)
    instant: tuple[datetime, OffsetNs] | None
    by: datetime


class Observation(Record):
    broker: UUID
    status: Literal["new", "pending_new", "accepted", "pending_cancel", "partially_filled",
                    "filled", "canceled", "expired", "rejected"]
    quantity: Shares
    price: Decimal | None
    filled: datetime | None
    offset_ns: OffsetNs = 0
    fee: Money | None
    daily: Charges | None = Field(default=None, exclude_if=lambda value: value is None)
    last_known: tuple[datetime, OffsetNs] | None = Field(default=None, exclude_if=lambda t: t is None)
    created_at: tuple[datetime, OffsetNs] | None = Field(default=None, exclude_if=lambda t: t is None)
    submitted_at: tuple[datetime, OffsetNs] | None = Field(default=None, exclude_if=lambda t: t is None)
    first_update: tuple[datetime, OffsetNs] | None = Field(default=None, exclude_if=lambda t: t is None)
    updated_at: tuple[datetime, OffsetNs] | None = Field(default=None, exclude_if=lambda t: t is None)
    first_fill_by: tuple[datetime, OffsetNs] | None = Field(default=None, exclude_if=lambda t: t is None)
    acknowledged_by: datetime | None = Field(default=None, exclude_if=lambda t: t is None)
    quantity_by: datetime | None = Field(default=None, exclude_if=lambda t: t is None)

    partials: tuple[Partial, ...] = Field(default=(), max_length=4, exclude_if=lambda rows: not rows)

    def order_times(self) -> tuple[tuple[datetime, int], ...]:
        return tuple(t for t in (self.created_at, self.submitted_at) if t is not None)

    @model_validator(mode="after")
    def _check_time(self):
        _require(len(self.partials) <= 4)
        previous = Decimal(0)
        for row in self.partials:
            _require(previous < row.quantity < self.quantity and row.by.utcoffset() == timedelta(0))
            if row.instant is not None:
                _exact(row.instant)
                _require(row.instant <= (row.by, 0))
            previous = row.quantity
        for pair in self.order_times():
            _exact(pair)
        if self.first_update is not None or self.updated_at is not None:
            _exact(self.first_update)
            _exact(self.updated_at)
            _require(self.first_update <= self.updated_at and all(t <= self.first_update for t in self.order_times()))
        if self.acknowledged_by is not None:
            _require(self.acknowledged_by.utcoffset() == timedelta(0))
        if self.quantity_by is not None:
            _require(self.quantity > 0 and self.quantity_by.utcoffset() == timedelta(0))
        if self.first_fill_by is not None:
            _exact(self.first_fill_by)
            _require(self.quantity > 0)
        if self.filled is None:
            _require(self.offset_ns == 0)
        if self.last_known is not None:
            _require(self.quantity > 0 and self.filled is None and self.last_known[0].utcoffset() == timedelta(0))
        return self

    @property
    def instant(self) -> tuple[datetime, int] | None:
        return None if self.filled is None else (self.filled, self.offset_ns)

    @property
    def lower_bound(self) -> tuple[datetime, int] | None:
        return self.instant or self.last_known

    def within(self, lower: datetime, upper: datetime) -> bool:
        return self.instant is not None and (lower, 0) <= self.instant <= (upper, 0)

    @property
    def terminal(self):
        return self.status in _TERMINAL

    def receipt(self, intent):
        """Only complete, cumulative order evidence may update the economic ledger."""
        self._check_time()  # Copies updated after wire validation must still respect the evidence shape.
        _require(self.broker.int and self.broker not in (intent.account, intent.asset))
        if self.daily is not None:
            _require(self.status == "filled" and self.filled and self.quantity and self.fee is not None)
        if not self.quantity:
            _require(self.status in _OPEN | _CANCEL | {"rejected"}
                     and self.price is self.filled is self.fee is None)
            if self.terminal:
                return Receipt(request=intent.request, broker=self.broker,
                               outcome="rejected" if self.status == "rejected" else "canceled")
            return None
        _require(self.status in _CANCEL | {"pending_cancel", "partially_filled", "filled"}
                 and self.price is not None and 0 < self.price < 10**16
                 and (self.filled is None or self.filled.utcoffset() == timedelta(0)))
        with localcontext() as ctx:
            ctx.prec = 64
            gross = (self.quantity * self.price).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        volume = self.quantity if intent.side == "sell" else gross
        _require(0 < gross < 10**16 and (self.fee is None or self.fee < gross)
                 and (intent.side == "sell" or self.daily is not None or self.fee in (None, 0))
                 and (volume == intent.size if self.status == "filled" else volume < intent.size))
        if self.filled is None or self.fee is None:
            return None
        outcome = "filled" if self.status == "filled" else "canceled" if self.terminal else "partial"
        return Receipt(request=intent.request, broker=self.broker, outcome=outcome,
                       quantity=self.quantity, gross=gross, filled=self.filled, fee=self.fee)


def _lifecycle(row, result):
    """Order facts within one reply, including any independent execution timestamp."""
    events = result.order_times()
    if result.instant is not None:
        _require(all(t <= result.instant for t in events))
        events += (result.instant,)
    if "expires_at" in row:
        expiry = fill_time(row["expires_at"])
        _require(all(t <= expiry for t in events))
    for field, status in (("canceled_at", "canceled"), ("expired_at", "expired"), ("failed_at", "rejected")):
        if row.get(field) is not None:
            _require(result.status == status)
            end = fill_time(row[field])
            _require(all(t <= end for t in events))
            events += (end,)
    if result.updated_at is not None:
        _require(all(t <= result.updated_at for t in events))


def decode(intent, raw: bytes, *, fees=None, timestamps=None, require_fee=False) -> Observation:
    """Decode order JSON only. Fee and last-fill supplements are indexed by broker order UUID."""
    try:
        _require(type(raw) is bytes and 0 < len(raw) <= 65536)
        row = json.loads(raw.decode("utf8"), object_pairs_hook=unique_keys, parse_constant=_invalid)
        position = "buy_to_open" if intent.side == "buy" else "sell_to_close"
        _require(type(row) is dict and row.keys() <= _FIELDS and all(row.get(k) is None for k in _EMPTY)
                 and row.get("position_intent", position) == position and row.get("origin") in (None, "client")
                 and row["asset_class"] == "us_equity"
                 and row.get("currency", "USD") == "USD" and row.get("replaced_at") is None
                 and row["asset_id"] == str(intent.asset) and row["order_class"] in ("", "simple")
                 and row.get("order_type", "market") == "market" and row["extended_hours"] is False
                 and row.get("legs") in (None, []) and all(row.get(field) is None for field in
                     ("replaced_by", "replaces", "limit_price", "stop_price", "trail_percent", "trail_price")))
        for field, value in json.loads(payload(intent)).items():
            if field in ("notional", "qty"):
                _require(_number(row[field]) == intent.size)
            else:
                _require(row[field] == value)
        _require(row.get("notional" if intent.side == "sell" else "qty") is None)
        broker = UUID(row["id"])
        _require(row["id"] == str(broker)
                 and ("order_id" not in row or row["order_id"] == row["id"])
                 and ("account_id" not in row or row["account_id"] == str(intent.account)))
        quantity = _number(row["filled_qty"])
        price = None if row["filled_avg_price"] is None else _number(row["filled_avg_price"])
        stamp, offset = (None, 0) if row["filled_at"] is None else fill_time(row["filled_at"])
        extra = (timestamps or {}).get(broker)
        if extra is not None:
            if type(extra) is datetime:
                extra = extra, 0
            _exact(extra)
            _require(stamp is None or (stamp, offset) == extra)
            stamp, offset = extra
        fee = (fees or {}).get(broker, Decimal(0) if intent.side == "buy" and not require_fee else None)
        update = None if row.get("updated_at") is None else fill_time(row["updated_at"])
        result = Observation(broker=broker, status=row["status"], quantity=quantity,
                             first_update=update, updated_at=update,
                             price=price, filled=stamp, offset_ns=offset,
                             created_at=None if row.get("created_at") is None else fill_time(row["created_at"]),
                             submitted_at=None if row.get("submitted_at") is None else fill_time(row["submitted_at"]),
                             fee=fee if quantity else None)
        _lifecycle(row, result)
        result.receipt(intent)
        return result
    except Exception:
        raise Malformed(raw) from None


@dataclass(frozen=True)
class _Fixture:
    account: UUID
    transport: Transport
    fees: dict
    timestamps: dict
    clock: Callable[[], datetime] | None

    def _call(self, method, path, body=None):
        try:
            status, raw = self.transport(method, path, body)
            _require(type(status) is int and type(raw) is bytes)
            return status, raw
        except Exception:
            raise ValueError("Unconfirmed fixture exchange") from None

    def _read(self, intent, method, *, before_post: Callable[[], None] | None = None):
        _require(intent.account == self.account)
        if method == "GET":
            _require(before_post is None)
            path = "/v2/orders:by_client_order_id?client_order_id=" + client_id(intent)
            status, raw = self._call("GET", path)
            if status == 404 and raw == b"{}":
                return None  # Exact fixture sentinel, never an interpretation of a LIVE 404.
        else:
            _require(method == "POST")
            body = payload(intent)
            if before_post is not None:
                before_post()
            status, raw = self._call("POST", "/v2/orders", body)
        _require(status == 200)
        return decode(intent, raw, fees=self.fees, timestamps=self.timestamps)

    def _cancel(self, identifier):
        _require(type(identifier) is UUID and identifier.int)
        _require(self._call("DELETE", "/v2/orders/" + str(identifier)) == (204, b""))


def synthetic(account: UUID, transport: Transport, *, fees=None, timestamps=None, clock=None):
    _require(type(account) is UUID and account.int and callable(transport)
             and (clock is None or callable(clock)))
    return _Fixture(account, transport, dict(fees or {}), dict(timestamps or {}), clock)
