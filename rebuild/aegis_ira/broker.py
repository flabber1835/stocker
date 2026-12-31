"""Roth DAY order codec. No key, origin, HTTP library, or live transport."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_EVEN, localcontext
from hashlib import sha256
import json
import re
from typing import Callable, Literal
from uuid import UUID

from stocker_batch.json_fields import unique_keys
from stocker_batch.paper_orders import valid_paper_symbol
from stocker_batch.postgres import canonical_json

from .guard import Money, Record, Shares, fixed
from .guard_journal import Intent, Receipt, _require


Transport = Callable[[str, str, bytes | None], tuple[int, bytes]]
_OPEN = {"new", "pending_new", "accepted", "pending_cancel"}
_CANCEL = {"canceled", "expired"}
_TERMINAL = _CANCEL | {"filled", "rejected"}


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


def _timestamp(raw):
    _require(type(raw) is str and re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|\+00:00)", raw))
    return datetime.fromisoformat(raw)


def _invalid(_):
    raise ValueError("invalid JSON")


class Observation(Record):
    broker: UUID
    status: Literal["new", "pending_new", "accepted", "pending_cancel", "partially_filled",
                    "filled", "canceled", "expired", "rejected"]
    quantity: Shares
    price: Decimal | None
    filled: datetime | None
    fee: Money | None

    @property
    def terminal(self):
        return self.status in _TERMINAL

    def receipt(self, intent):
        """Only complete, cumulative order evidence may update the economic ledger."""
        _require(self.broker.int)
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
                 and (intent.side == "sell" or self.fee == 0)
                 and (volume == intent.size if self.status == "filled" else volume < intent.size))
        if self.filled is None or self.fee is None:
            return None
        outcome = "filled" if self.status == "filled" else "canceled" if self.terminal else "partial"
        return Receipt(request=intent.request, broker=self.broker, outcome=outcome,
                       quantity=self.quantity, gross=gross, filled=self.filled, fee=self.fee)


def decode(intent, raw: bytes, *, fees=None, timestamps=None) -> Observation:
    """Decode order JSON only. Fee and last-fill supplements are indexed by broker order UUID."""
    try:
        _require(type(raw) is bytes and 0 < len(raw) <= 65536)
        row = json.loads(raw.decode("utf8"), object_pairs_hook=unique_keys, parse_constant=_invalid)
        _require(type(row) is dict and row["asset_class"] == "us_equity"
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
        _require(row["id"] == str(broker))
        quantity = _number(row["filled_qty"])
        price = None if row["filled_avg_price"] is None else _number(row["filled_avg_price"])
        stamp = None if row["filled_at"] is None else _timestamp(row["filled_at"])
        extra = (timestamps or {}).get(broker)
        _require(stamp is None or extra is None or stamp == extra)
        fee = (fees or {}).get(broker, Decimal(0) if intent.side == "buy" else None)
        result = Observation(broker=broker, status=row["status"], quantity=quantity,
                             price=price, filled=stamp or extra,
                             fee=fee if quantity else None)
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
    slippage_bps: int
    clock: Callable[[], datetime] | None

    def _call(self, method, path, body=None):
        try:
            status, raw = self.transport(method, path, body)
            _require(type(status) is int and type(raw) is bytes)
            return status, raw
        except Exception:
            raise ValueError("Unconfirmed fixture exchange") from None

    def _read(self, intent, method):
        _require(intent.account == self.account)
        if method == "GET":
            path = "/v2/orders:by_client_order_id?client_order_id=" + client_id(intent)
            status, raw = self._call("GET", path)
            if status == 404 and raw == b"{}":
                return None  # Exact fixture sentinel, never an interpretation of a LIVE 404.
        else:
            _require(method == "POST")
            status, raw = self._call("POST", "/v2/orders", payload(intent))
        _require(status == 200)
        return decode(intent, raw, fees=self.fees, timestamps=self.timestamps)

    def _cancel(self, identifier):
        _require(type(identifier) is UUID and identifier.int)
        _require(self._call("DELETE", "/v2/orders/" + str(identifier)) == (204, b""))


def synthetic(account: UUID, transport: Transport, *, fees=None, timestamps=None,
              slippage_bps=100, clock=None):
    _require(type(account) is UUID and account.int and callable(transport)
             and type(slippage_bps) is int and 0 <= slippage_bps <= 100
             and (clock is None or callable(clock)))
    return _Fixture(account, transport, dict(fees or {}), dict(timestamps or {}), slippage_bps, clock)
