"""Read-only comparison of recorded RC1 expectations with isolated PAPER."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from typing import Literal
from urllib.parse import quote
from uuid import UUID

from .alpaca_data import MARKET_ZONE
from .alpaca_paper import PaperAccount, PaperClient, PaperPosition, PaperReadBlocked
from .paper_orders import TradingAccount, require_trading_enabled
from .planning import Positive, session_input
from .postgres import canonical_json
from .v3_feed import Listing


class ActiveAccount(PaperAccount):
    status: Literal["ACTIVE"]
    trading_blocked: Literal[False]


class OpeningAccount(TradingAccount):
    status: Literal["ACTIVE"]
    last_equity: Positive


def opening_account(client: PaperClient) -> OpeningAccount:
    try:
        bound = client.account(OpeningAccount)
    except ValueError:
        raise PaperReadBlocked("RC1_BROKER_EVIDENCE_INVALID") from None
    require_trading_enabled(bound)
    return bound


def order_account(client: PaperClient, prior_equity: Decimal | None) -> OpeningAccount:
    bound = opening_account(client)
    if bound.last_equity != prior_equity:
        raise PaperReadBlocked("RC1_EQUITY_DISCREPANCY")
    return bound


class Position(PaperPosition):
    asset_id: UUID


@dataclass(frozen=True)
class Activity:
    identifier: str
    content: bytes
    fingerprint: str


@dataclass(frozen=True)
class Snapshot:
    account: UUID
    session: date
    cash: Decimal
    positions: tuple[Position, ...]
    activity: tuple[Activity, ...]


def _check(condition):
    if not condition:
        raise PaperReadBlocked("RC1_BROKER_EVIDENCE_INVALID")


def require_long_positions(positions: tuple[Position, ...]) -> None:
    """Apply the same position rules to statements and current broker reads."""
    _check(all(p.asset_id.int and p.side == "long" and p.shares > 0 for p in positions))
    _check(len({p.asset_id for p in positions}) == len({p.symbol for p in positions}) == len(positions))


def capture(session: date, rows: list[dict]) -> tuple[Activity, ...]:
    seen = {}
    for row in rows:
        _check(isinstance(row, dict))
        identifier, kind = row.get("id"), row.get("activity_type")
        _check(isinstance(identifier, str) and identifier.strip() and identifier not in seen
               and isinstance(kind, str) and kind.strip())
        if kind == "FILL":
            stamp = datetime.fromisoformat(row["transaction_time"])
            _check(stamp.tzinfo and stamp.astimezone(MARKET_ZONE).date() == session)
        else:
            _check(session_input(row.get("date")) == session)
        content = canonical_json(row)
        seen[identifier] = Activity(identifier, content, sha256(content).hexdigest())
    return tuple(seen.values())


def activity_history(client: PaperClient, session: date):
    """Read one date through the short final page, preserving provider order."""
    path = f"/v2/account/activities?date={session.isoformat()}&page_size=100"
    request = path
    rows, activities, seen = [], [], set()
    for _ in range(100):
        page = client.request(request)
        _check(isinstance(page, list) and len(page) <= 100)
        for activity in capture(session, page):
            _check(activity.identifier not in seen)
            seen.add(activity.identifier)
            activities.append(activity)
        rows.extend(page)
        if len(page) < 100:
            return rows, tuple(activities)
        request = path + "&page_token=" + quote(activities[-1].identifier, safe="")
    raise PaperReadBlocked("RC1_ACTIVITY_HISTORY_INCOMPLETE")


def observe(client: PaperClient, account: UUID, session: date, *, expected: OpeningAccount | None = None) -> Snapshot:
    """Current positions cannot be used to reconstruct an earlier date."""
    _check(account.int and client.account_id == account)
    try:
        bound = client.account(ActiveAccount) if expected is None else opening_account(client)
        _check(expected is None or bound == expected)
        clock = datetime.fromisoformat(client.request("/v2/clock")["timestamp"])
        _check(clock.tzinfo and clock.astimezone(MARKET_ZONE).date() == session
               and abs(datetime.now(timezone.utc) - clock) <= timedelta(minutes=2))
        _check(not client.open_orders())
        raw = client.request("/v2/positions")
        _check(isinstance(raw, list))
        positions = tuple(Position.model_validate(p) for p in raw)
        require_long_positions(positions)
        _, activities = activity_history(client, session)
        _check(bound.cash >= 0)
        return Snapshot(bound.id, session, bound.cash, positions, activities)
    except (TypeError, ValueError, KeyError, OverflowError):
        raise PaperReadBlocked("RC1_BROKER_EVIDENCE_INVALID") from None


def compare(snapshot: Snapshot, account: UUID, session: date, cash: Decimal,
            holdings: dict[str, Decimal], listings: dict[str, Listing], activities: dict[str, str]):
    """Expected balances include only independently explained changes."""
    _check(snapshot.account == account and snapshot.session == session)
    require_long_positions(snapshot.positions)
    expected = {}
    for sid, quantity in holdings.items():
        item = listings.get(sid)
        _check(item and item.session == session and item.asset_id.int and item.asset_id not in expected
               and quantity.is_finite() and quantity > 0)
        expected[item.asset_id] = (item.ticker, quantity)
    actual = {p.asset_id: (p.symbol, p.shares) for p in snapshot.positions}
    if len(actual) != len(snapshot.positions) or expected != actual:
        raise PaperReadBlocked("RC1_POSITION_DISCREPANCY")
    if (len(activities) != len(snapshot.activity)
            or activities != {a.identifier: a.fingerprint for a in snapshot.activity}):
        raise PaperReadBlocked("RC1_ACTIVITY_DISCREPANCY")
    if snapshot.cash != cash:
        raise PaperReadBlocked("RC1_CASH_DISCREPANCY")
