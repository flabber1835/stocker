"""Offline comparison of two independent, bounded reads. No spending decision."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext
from hashlib import sha256
import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field

from stocker_batch.postgres import canonical_json
from . import broker, guard


@dataclass(frozen=True, repr=False)
class Page:
    token: str | None
    rows: list[dict]


@dataclass(frozen=True, repr=False)
class Read:
    started: datetime
    received: datetime
    account: dict
    configuration: dict
    assets: list[dict]
    positions: list[dict]
    orders: list[dict]
    since: datetime
    pages: tuple[Page, ...]


class _Private(guard.Record):
    model_config = ConfigDict(hide_input_in_errors=True)

    def __repr_args__(self):
        return ()


class Position(_Private):
    asset: UUID
    symbol: str
    quantity: guard.Shares
    available: guard.Shares | None


class Reservation(_Private):
    order: UUID
    asset: UUID
    client: str
    side: Literal["buy", "sell"]
    quantity: guard.Shares | None
    notional: guard.Money | None
    filled: guard.Shares
    status: str
    digest: guard.Digest


class Activity(_Private):
    key: str
    kind: str
    asset: UUID | None
    created: datetime | None
    digest: guard.Digest


_Client = Annotated[str, Field(min_length=1, max_length=48, pattern=r"^[!-~]+$")]


class Fill(Activity):
    order: UUID
    client: _Client | None = Field(default=None, exclude_if=lambda value: value is None)
    symbol: str
    side: Literal["buy", "sell"]
    event: Literal["partial_fill", "fill"]
    executed: datetime
    offset_ns: guard.OffsetNs = 0
    quantity: guard.Shares
    cumulative: guard.Shares
    leaves: guard.Shares
    price: Decimal

    @property
    def instant(self) -> tuple[datetime, int]:
        return self.executed, self.offset_ns


class FilledOrder(_Private):
    order: UUID
    client: _Client | None = Field(default=None, exclude_if=lambda value: value is None)
    asset: UUID
    symbol: str
    side: Literal["buy", "sell"]
    quantity: guard.Shares
    price: Decimal
    gross: guard.Money
    sent: datetime
    filled: datetime
    offset_ns: guard.OffsetNs = 0
    order_times: tuple[tuple[datetime, guard.OffsetNs], ...] = Field(
        default=(), max_length=2, exclude_if=lambda values: not values)
    first_fill_by: tuple[datetime, guard.OffsetNs] | None = Field(default=None, exclude_if=lambda v: v is None)
    partials: tuple[broker.Partial, ...] = Field(default=(), max_length=4, exclude_if=lambda rows: not rows)


class Posting(Activity):
    created_offset_ns: guard.OffsetNs = Field(default=0, exclude_if=lambda value: value == 0)
    effective: date
    net: Decimal | None
    symbol: str | None
    order: UUID | None
    subtype: str | None


_TRANSFERS = {"TRANS", "ACATC", "ACATS", "CSD", "CSW", "FOPT", "JNL", "JNLC", "JNLS"}
_FEES = {"FEE", "DIVFEE"}
_MAX_IDS = 16_384
_RESTRICTIONS = ("trading_blocked", "account_blocked", "trade_suspended_by_user",
                 "shorting_enabled", "transfers_blocked")


class Snapshot(_Private):
    account: UUID
    observed: datetime
    received: datetime
    since: datetime
    cash: Decimal
    power: Decimal
    positions: tuple[Position, ...]
    orders: tuple[Reservation, ...]
    activities: tuple[Fill | Posting, ...]
    seen_ids: Annotated[tuple[guard.Digest, ...], Field(max_length=_MAX_IDS)]
    new_keys: tuple[str, ...]
    transfer_planned: bool | None
    transfer_review: bool
    pending_transfer_in: Decimal | None
    pending_transfer_out: Decimal | None
    accrued_fees: Decimal | None
    pending_reg_taf_fees: Decimal | None
    intraday_adjustments: Decimal | None
    settled: None = None
    trading: Literal[False] = False

    @property
    def new_activities(self) -> tuple[Fill | Posting, ...]:
        keys = set(self.new_keys)
        return tuple(a for a in self.activities if a.key in keys)

    @property
    def posted_fees(self) -> tuple[Posting, ...]:
        """Signed observed postings, never a further deduction from cash."""
        return tuple(a for a in self.new_activities if isinstance(a, Posting) and a.kind in _FEES)

    @property
    def transfers(self) -> str:
        if self.transfer_planned or self.pending_transfer_in or self.pending_transfer_out:
            return "pending"
        if self.transfer_review or any(a.kind in _TRANSFERS for a in self.activities):
            return "review"
        if None in (self.transfer_planned, self.pending_transfer_in, self.pending_transfer_out):
            return "unknown"
        return "clear"

    @property
    def commitments(self) -> Decimal | None:
        """Only explicit zero obligations. Requires separate cash and fill reconciliation."""
        if (self.transfers != "clear" or self.orders
                or any(p.available != p.quantity for p in self.positions)
                or any(v != 0 for v in (self.accrued_fees, self.pending_reg_taf_fees, self.intraday_adjustments))
                or any(a.kind not in _FEES | {"DIV", "FILL"} for a in self.activities)):
            return None
        return Decimal(0)


def _check(ok):
    if not ok:
        raise ValueError("Unverified inventory")


def _utc(t):
    _check(type(t) is datetime and t.utcoffset() == timedelta(0))
    return t


def _stamp(text):
    return guard.fill_time(text)[0]


def _amount(text):
    _check(type(text) is str and re.fullmatch(r"-?\d{1,16}(?:\.\d{1,12})?", text, re.ASCII))
    return Decimal(text)


def _optional(row, name):
    return None if row.get(name) is None else _amount(row[name])


def _id(text):
    _check(type(text) is str and len(text) == 36)
    value = UUID(text)
    _check(value.int and str(value) == text)
    return value


def _bound(row, account):
    _check(type(row) is dict and ("account_id" not in row or _id(row["account_id"]) == account))


def _digest(row):
    # Bounded, flat broker records. Retain evidence of unmodelled fields changing.
    _check(len(row) <= 80 and all(type(k) is str and len(k) <= 64 and
                                 (v is None or type(v) is bool or type(v) is str and len(v) <= 1024)
                                 for k, v in row.items()))
    return sha256(canonical_json(row)).hexdigest()


def _activity_key(key):
    _check(type(key) is str and 3 <= len(key) <= 160 and "::" in key and key.isascii() and key.isprintable())


def _activity(row, account, read):
    _bound(row, account)
    key, kind = row["id"], row["activity_type"]
    _activity_key(key)
    _check(type(kind) is str and re.fullmatch("[A-Z_]{1,32}", kind) and row.get("currency", "USD") == "USD")
    created, remainder = (None, 0) if row.get("created_at") is None else guard.fill_time(row["created_at"])
    _check(created is None or read.since < created <= read.received)
    asset = None if row.get("asset_id") is None else _id(row["asset_id"])
    values = dict(key=key, kind=kind, asset=asset, created=created, digest=_digest(row))
    order = None if row.get("order_id") is None else _id(row["order_id"])
    if kind == "FILL":
        _check(row.get("asset_class", "us_equity") == "us_equity" and guard.valid_paper_symbol(row["symbol"]))
        expected = "filled" if row["type"] == "fill" else "partially_filled"
        _check(row.get("status", "executed") == "executed" and row.get("order_status", expected) == expected)
        if "client_order_id" in row:
            _check(row["client_order_id"] is not None)
            values["client"] = row["client_order_id"]
        executed, offset = guard.fill_time(row["transaction_time"])
        _check(created is None or (executed, offset) <= (created, remainder))
        fill = Fill(**values, order=order, symbol=row["symbol"], side=row["side"], event=row["type"],
                    executed=executed, offset_ns=offset, price=_amount(row["price"]),
                    quantity=_amount(row["qty"]), cumulative=_amount(row["cum_qty"]),
                    leaves=_amount(row["leaves_qty"]))
        _check(fill.executed <= read.received and fill.cumulative >= fill.quantity > 0 and fill.price > 0)
        return fill
    net = _optional(row, "net_amount")
    if kind == "FEE" and "activity_sub_type" in row and "activity_subtype" in row:
        _check(row["activity_sub_type"] == row["activity_subtype"])
    if kind in _FEES | {"DIV"}:
        _check(row["status"] == "executed" and row["currency"] == "USD" and net is not None and
               (net < 0 if kind in _FEES else net > 0))
    return Posting(**values, created_offset_ns=remainder, effective=date.fromisoformat(row["date"]),
                   net=net, symbol=row.get("symbol"),
                   order=order, subtype=row.get("activity_sub_type"))


def _history(read, account):
    _check(type(read.pages) is tuple and 1 <= len(read.pages) <= 16)
    records = {}
    token = None
    for index, page in enumerate(read.pages):
        _check(type(page) is Page and page.token == token and type(page.rows) is list)
        _check(len(page.rows) < 100 if index == len(read.pages) - 1 else len(page.rows) == 100)
        for row in page.rows:
            item = _activity(row, account, read)
            _check(item.key not in records)
            records[item.key] = item
            token = item.key
    return tuple(records[k] for k in sorted(records))


def _reservation(row, asset):
    _check(row["type"] == "market" and row["time_in_force"] == "day" and row["extended_hours"] is False
           and row["order_class"] in ("", "simple") and row.get("legs") is None)
    order = Reservation(order=_id(row["id"]), asset=asset, client=row["client_order_id"], side=row["side"],
                        quantity=_optional(row, "qty"), notional=_optional(row, "notional"),
                        filled=_amount(row["filled_qty"]), status=row["status"], digest=_digest(row))
    _check(order.client and order.status and (
        order.side == "sell" and order.notional is None and order.quantity is not None and order.quantity > order.filled
        or order.side == "buy" and order.quantity is None and order.notional is not None and order.notional >= 1))
    return order


def _inventory(read, account, names):
    _check(type(read.assets) is list and len(read.assets) == len(names))
    _check(type(read.orders) is list and len(read.orders) < 500)
    _check(type(read.positions) is list and len(read.positions) <= 21)
    seen, positions, orders = set(), {}, {}
    for row in read.assets:
        _bound(row, account)
        asset = _id(row["id"])
        _check(asset not in seen and names[asset] == row["symbol"] and row["class"] == "us_equity"
               and row["status"] == "active" and row["tradable"] is True and row["fractionable"] is True)
        seen.add(asset)
    for row in read.positions + read.orders:
        _bound(row, account)
        _check(names[_id(row["asset_id"])] == row["symbol"] and row["asset_class"] == "us_equity")
    for row in read.positions:
        asset = _id(row["asset_id"])
        item = Position(asset=asset, symbol=row["symbol"], quantity=_amount(row["qty"]),
                        available=_optional(row, "qty_available"))
        _check(row["side"] == "long" and asset not in positions and item.quantity > 0
               and (item.available is None or item.available <= item.quantity))
        positions[asset] = item
    for row in read.orders:
        item = _reservation(row, _id(row["asset_id"]))
        _check(item.order not in orders)
        orders[item.order] = item
    _check(len({o.client for o in orders.values()}) == len(orders))
    return tuple(positions[k] for k in sorted(positions)), tuple(orders[k] for k in sorted(orders))


def _facts(read, account, number, names):
    row, config = read.account, read.configuration
    _bound(row, account)
    _bound(config, account)
    _check(_id(row["id"]) == account and row["account_number"] == number and row["status"] == "ACTIVE"
           and row["currency"] == "USD" and _amount(row["multiplier"]) == 1
           and all(row[k] is False for k in _RESTRICTIONS))
    _check(row.get("account_type", "ira") == "ira" and
           all(row.get(k, "roth") == "roth" for k in ("account_sub_type", "account_subtype", "ira_type")))
    _check(config["fractional_trading"] is True and config["suspend_trade"] is False
           and _amount(config["max_margin_multiplier"]) == 1)
    positions, orders = _inventory(read, account, names)
    cash, power = _amount(row["cash"]), _amount(row["buying_power"])
    _check(min(cash, power) >= 0 and _amount(row["short_market_value"]) == 0)
    if not positions:
        _check(_amount(row["long_market_value"]) == 0 and _amount(row["equity"]) == cash)
    return dict(cash=cash, power=power, positions=positions, orders=orders, activities=_history(read, account),
                **{k: _optional(row, k) for k in ("pending_transfer_in", "pending_transfer_out", "accrued_fees",
                                                  "pending_reg_taf_fees", "intraday_adjustments")})


def _roll(account, since, started, activities, prior):
    """Expire payloads only. An old ID stays consumed even if a later row changes every other field."""
    def identity(key):
        return sha256(f"roth-inventory/1/{account}/{key}".encode("ascii")).hexdigest()

    current = {a.key: a for a in activities}
    previous, seen = {}, set()
    if prior is not None:
        _check(prior.account == account and _utc(prior.since) <= since < _utc(prior.observed)
               <= _utc(prior.received) <= started)
        seen = set(prior.seen_ids)
        _check(tuple(sorted(seen)) == prior.seen_ids)
        previous = {a.key: a for a in prior.activities}
        _check(len(previous) == len(prior.activities))
        for key, item in previous.items():
            _check(identity(key) in seen)
            if key in current:
                _check(current[key] == item)
            else:
                _check(item.created is not None and _utc(item.created) <= since)
    new = tuple(key for key in current if key not in previous)
    for key in new:
        digest = identity(key)
        _check(digest not in seen and len(seen) < _MAX_IDS)
        seen.add(digest)
    return new, tuple(sorted(seen))


def compare(first: Read, second: Read, *, account: UUID, number: str, assets: tuple[guard.Asset, ...],
            now: datetime, since: datetime, prior: Snapshot | None = None,
            transfer_planned: bool | None = None) -> Snapshot:
    """Return private facts only. Caller owns the verified predecessor and the account journal."""
    try:
        _check(type(account) is UUID and account.int and type(number) is str
               and re.fullmatch("[A-Za-z0-9]{6,32}", number))
        _check(type(assets) is tuple and 1 <= len(assets) <= 41)
        names = {a.asset: a.symbol for a in assets}
        _check(len(names) == len(set(names.values())) == len(assets) and account not in names
               and all(type(uid) is UUID and uid.int and guard.valid_paper_symbol(s) for uid, s in names.items()))
        _check(type(first) is Read and type(second) is Read and _utc(first.since) == _utc(second.since) == _utc(since))
        _check(since < _utc(first.started) <= _utc(first.received) <= _utc(second.started)
               <= _utc(second.received) <= _utc(now) <= first.started + timedelta(seconds=2))
        facts = _facts(first, account, number, names)
        _check(facts == _facts(second, account, number, names))
        symbols = {s: uid for uid, s in names.items()}
        for event in facts["activities"]:
            if event.asset is not None and event.symbol is not None:
                _check(names.get(event.asset, event.symbol) == event.symbol
                       and symbols.get(event.symbol, event.asset) == event.asset)
        if prior is not None:
            prior = Snapshot.model_validate(prior)
            _check(all(names[p.asset] == p.symbol for p in prior.positions))
        new, seen = _roll(account, since, first.started, facts["activities"], prior)
        return Snapshot(account=account, observed=first.started, received=second.received, since=since,
                        transfer_planned=transfer_planned,
                        transfer_review=prior is not None and prior.transfers in ("pending", "review"),
                        new_keys=new, seen_ids=seen, **facts)
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
        raise ValueError("Unverified Roth inventory") from None


def _fill_price(value, places):
    # Bound each source's precision before multiplying, including on copied models.
    _check(value.is_finite() and 0 < value < 10**16 and value.as_tuple().exponent >= -places)


def _match_order(order, rows, observed):
    _fill_price(order.price, 18)
    sent = previous = (_utc(order.sent), 0)
    # Creation and submission each precede the first execution, in either order.
    for stamp, offset in order.order_times:
        instant = (_utc(stamp), offset)
        _check(sent <= instant)
        previous = max(previous, instant)
    final = (_utc(order.filled), order.offset_ns)
    _check(order.quantity > 0 and order.gross > 0 and previous <= final <= (observed, 0))
    components = sorted(rows, key=lambda item: item.cumulative)
    if order.first_fill_by is not None:
        stamp, offset = order.first_fill_by
        _check(components and components[0].instant <= (_utc(stamp), offset) <= final)
    quantity = amount = Decimal(0)
    samples = iter(order.partials)
    sample = next(samples, None)
    for row in components:
        _fill_price(row.price, 12)
        _check(row.client is None or row.client == order.client)
        _check((row.asset, row.symbol, row.side) == (order.asset, order.symbol, order.side))
        _utc(row.executed)
        _check(previous <= row.instant <= final)
        previous = row.instant
        quantity += row.quantity
        _check(row.quantity > 0 and row.cumulative == quantity and quantity + row.leaves == order.quantity)
        _check(row.event == ("partial_fill" if row.leaves else "fill"))
        amount += row.quantity * row.price
        if sample is not None and quantity >= sample.quantity:
            _check(quantity == sample.quantity < order.quantity and amount == quantity * sample.price
                   and row.instant <= (_utc(sample.by), 0) <= (observed, 0)
                   and (sample.instant is None or sample.instant == row.instant))
            sample = next(samples, None)
    _check(sample is None)
    _check(quantity == order.quantity and previous == final and amount == order.quantity * order.price)
    _check(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN) == order.gross)


def verify_fills(snapshot: Snapshot, orders: tuple[FilledOrder, ...]) -> None:
    """Match a closed synthetic activity history. Cash, fees and spending authority remain separate."""
    try:
        # At most 10 integral + 9 fractional quantity digits and 16 + 18 price digits.
        # The cumulative quantity cannot exceed the order, so 64 digits keeps the sum exact.
        with localcontext(Context(prec=64)):
            _check(type(snapshot) is Snapshot and type(orders) is tuple and
                   len(orders) <= len(snapshot.activities) < 1600)
            _check(all(type(row) is Fill for row in snapshot.activities)
                   and all(type(order) is FilledOrder for order in orders))
            snapshot = Snapshot.model_validate(snapshot)
            orders = tuple(FilledOrder.model_validate(order) for order in orders)
            observed = _utc(snapshot.observed)
            _check(snapshot.account.int and _utc(snapshot.since) < observed <= _utc(snapshot.received))
            groups = {o.order: [] for o in orders}
            assets = {o.asset for o in orders}
            _check(len(groups) == len(orders) and groups.keys().isdisjoint(assets)
                   and snapshot.account not in groups and snapshot.account not in assets)
            _check(len(assets) == len({o.symbol for o in orders}) == len({(o.asset, o.symbol) for o in orders}))
            keys = set()
            for row in snapshot.activities:
                _activity_key(row.key)
                _check(row.created is None or snapshot.since < row.executed <= _utc(row.created) <= observed)
                _check(row.kind == "FILL" and row.key not in keys and row.order in groups)
                keys.add(row.key)
                groups[row.order].append(row)
            for order in orders:
                _check(order.order.int and order.asset.int and guard.valid_paper_symbol(order.symbol))
                _match_order(order, groups[order.order], observed)
            return
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
        pass
    raise ValueError("Unreconciled simulated fill")
