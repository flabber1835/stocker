"""Shared preflight and order evidence for Alpaca PAPER."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
import re
from time import monotonic, sleep
from typing import Annotated, Callable, Literal
from urllib.parse import urlencode
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, Field, StrictBool, ValidationError

from . import execution, paper_coordination
from .alpaca_paper import (
    REPLACEMENT_STATES, ClosingEquity, FiniteDecimal, PaperAccount, PaperClient, PaperOrder, PaperReadBlocked,
    check_equity, client_from_environment,
)
from .execution import ACCOUNT_LOCK
from .paper_coordination import CLAIMS, CoordinationUnavailable, SubmissionClaims
from .planning import closing_calendar, decimal_text
from .purchase_cost import TERMINAL_WITHOUT_FULL_FILL

OPENING_WINDOW = timedelta(minutes=15)
PENDING_NEW_WAITS = (4, 3, 4, 4)

CLOSE_BUFFER_SECONDS = 60
MARKET_ZONE = ZoneInfo("America/New_York")
TERMINAL_BROKER_STATES = TERMINAL_WITHOUT_FULL_FILL | {"filled"}
UNSENT_REASONS = ("PAPER_MARKET_WINDOW_ELAPSED", "RC1_MIGRATION_NOT_RELEASED", "RC1_AUTOMATION_HELD")
BROKER_EVIDENCE = ("broker_order_id", "broker_status", "filled_at", "filled_shares", "fill_price", "remaining_shares")
FillDecimal = Annotated[FiniteDecimal, Field(max_digits=28, decimal_places=18)]


def fill_status_matches(broker: str, *, has_fill: bool) -> bool:
    """Check broker evidence independently of whether local reconciliation finished."""
    return ((broker != "rejected" or not has_fill)
            and (broker not in {"filled", "partially_filled"} or has_fill))


def fill_matches_session(filled_at: object, session: str) -> bool:
    if not isinstance(filled_at, str):
        return False
    try:
        timestamp = datetime.fromisoformat(filled_at)
        return timestamp.tzinfo is not None and timestamp.astimezone(MARKET_ZONE).date().isoformat() == session
    except (ValueError, OverflowError):
        return False


class TradingAccount(PaperAccount):
    trading_blocked: StrictBool
    account_blocked: StrictBool


class OpeningAccount(TradingAccount):
    status: Literal["ACTIVE"]
    last_equity: ClosingEquity
    trade_suspended_by_user: StrictBool


def opening_account(client: PaperClient, *, model: type[OpeningAccount] = OpeningAccount) -> OpeningAccount:
    try:
        bound = client.account(model)
    except ValueError:
        raise PaperReadBlocked("RC1_BROKER_EVIDENCE_INVALID") from None
    require_trading_enabled(bound)
    return bound


def order_account(client: PaperClient, prior_equity: Decimal | None, *,
                  model: type[OpeningAccount] = OpeningAccount) -> OpeningAccount:
    bound = opening_account(client, model=model)
    if bound.last_equity != prior_equity:
        raise PaperReadBlocked("RC1_EQUITY_DISCREPANCY")
    return bound


class MarketClock(BaseModel):
    timestamp: AwareDatetime
    is_open: StrictBool
    next_close: AwareDatetime


class Asset(BaseModel):
    symbol: str
    asset_class: Literal["us_equity"] = Field(alias="class")
    status: Literal["active"]
    tradable: StrictBool
    fractionable: StrictBool


class MarketOrder(PaperOrder):
    asset_id: str | None = None
    filled_at: str | None = None
    canceled_at: str | None = None
    expired_at: str | None = None
    failed_at: str | None = None
    type: Literal["market"]
    time_in_force: Literal["day"]
    filled_qty: FillDecimal
    filled_avg_price: FillDecimal | None = None

    def matches(self, pending: dict, side: str, *, max_wire=None) -> bool:
        price = self.filled_avg_price
        prior = Decimal(pending.get("filled_shares", "0"))
        if pending.get("broker_status") in REPLACEMENT_STATES:
            return False
        if self.status != "filled" and self.filled_at is not None:
            # Only a final receipt can record a completion time.
            if max_wire is None or self.status != "partially_filled":
                return False
            from . import aegis_evidence

            if not aegis_evidence.times(pending["target_session"], self.filled_at,
                                        intent=pending.get("intent_at"), wire=max_wire, record=pending):
                return False
        # The broker order can be final while the position is still unconfirmed.
        if pending.get("broker_status") in TERMINAL_BROKER_STATES and (
                self.status != pending["broker_status"] or self.filled_qty != prior
                or self.filled_at != pending.get("filled_at")):
            return False
        if (self.filled_qty > prior > 0 and price is not None
                and Fraction(self.filled_qty) * Fraction(price) <= Fraction(prior) * Fraction(pending["fill_price"])):
            return False
        return (
            self.id.int != 0
            and self.client_order_id == pending["client_order_id"]
            and self.symbol == pending["security_id"]
            and ("asset_id" not in pending or "asset_id" not in self.model_fields_set
                 or self.asset_id == pending["asset_id"])
            and self.side == side
            and self.filled_qty >= 0
            and ("broker_order_id" not in pending or pending["broker_order_id"] == str(self.id))
            and self.filled_qty >= prior
            and ("filled_at" not in pending or self.filled_at == pending["filled_at"])
            and (not prior or self.filled_qty > prior or price == Decimal(pending["fill_price"]))
            and (price is None if self.filled_qty == 0 else price is not None and price > 0)
            and (self.status == "canceled" or self.canceled_at is None)
            and (self.status == "expired" or self.expired_at is None)
            and (self.status == "rejected" or self.failed_at is None)
            and fill_status_matches(self.status, has_fill=self.filled_qty > 0)
        )

    def evidence(self, pending: dict) -> dict:
        result = {**pending, "broker_order_id": str(self.id), "broker_status": self.status}
        if self.filled_qty and self.filled_avg_price is not None:
            result["filled_shares"] = decimal_text(self.filled_qty)
            result["fill_price"] = decimal_text(self.filled_avg_price)
        if self.status in TERMINAL_WITHOUT_FULL_FILL:
            result["status"] = "partial" if self.filled_qty else "blocked"
            result["reason"] = f"PAPER_ORDER_{self.status.upper()}"
        return result


def _order_response(client, raw):
    check_equity(raw, client.account_id)
    if isinstance(raw, dict) and "order_id" in raw and raw["order_id"] != raw.get("id"):
        raise PaperReadBlocked("PAPER_ORDER_EVIDENCE_MISMATCH")
    return raw


def lookup_order(client: PaperClient, order_id: str):
    query = urlencode({"client_order_id": order_id})
    return _order_response(client, client.request(f"/v2/orders:by_client_order_id?{query}", allow_missing=True))


def existing_order(client: PaperClient, order_id: str) -> PaperOrder | None:
    raw = lookup_order(client, order_id)
    if raw is None:
        return None
    order = PaperOrder.model_validate(raw)
    if order.id.int == 0 or order.client_order_id != order_id:
        raise PaperReadBlocked("PAPER_ORDER_EVIDENCE_MISMATCH")
    return order


def require_trading_enabled(account: TradingAccount) -> None:
    if (account.trading_blocked or account.account_blocked
            or isinstance(account, OpeningAccount) and account.trade_suspended_by_user):
        raise PaperReadBlocked("PAPER_ACCOUNT_TRADING_BLOCKED")


@contextmanager
def _transition(connection, claims):
    if claims is None or claims.connection is not connection:
        # A separate coordinator retains its own durable submission transaction.
        yield
        return
    if not connection.autocommit or connection.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
        raise PaperReadBlocked("PAPER_COMMIT_REQUIRED")
    with connection.transaction():
        connection.execute("SET LOCAL synchronous_commit = on")
        yield


class _AlreadyClaimed(Exception):
    pass


@dataclass(frozen=True)
class LocalClaim:
    claims: SubmissionClaims
    owner: UUID
    pending: dict

    def refuse(self, order_id, reason):
        """Only the original local dispatcher can attest that it did not call transport."""
        db = self.claims.connection
        if (self.pending.get("client_order_id") != order_id or self.pending.get("status") != "unknown"
                or self.pending.get("plan_approval_id") != self.claims.approval_id
                or self.pending.get("reason") != "RECONCILIATION_REQUIRED"
                or any(k in self.pending for k in BROKER_EVIDENCE) or reason not in UNSENT_REASONS):
            raise CoordinationUnavailable
        refused = dict(self.pending, status="blocked", reason=reason)
        with _transition(db, self.claims):
            self.claims.release_unsent(order_id, self.owner)
            updated = db.execute(f"""
                UPDATE {execution.INTENTS} SET result=%s WHERE client_order_id=%s AND result=%s
            """, (Jsonb(refused), order_id, Jsonb(self.pending)))
            if updated.rowcount != 1:
                raise CoordinationUnavailable
        return refused


def prepare_submission(connection, claims: SubmissionClaims | None, prepare: Callable[[], dict],
                       expired: Callable[[], bool], *,
                       check_before_claim: bool = False) -> tuple[dict, bool, LocalClaim | None]:
    """In RC1 the intent and claim commit together. No broker I/O in either transition."""
    claiming_locally = False
    try:
        with _transition(connection, claims):
            pending = prepare()
            order_id = pending["client_order_id"]
            refused = {**pending, "status": "blocked", "reason": "PAPER_MARKET_WINDOW_ELAPSED"}
            if check_before_claim and expired():
                return execution.finish(connection, refused), False, None
            if claims is None:
                return pending, True, None
            claiming_locally = claims.connection is connection
            owner = claims.claim(order_id)
            claiming_locally = False
            if owner is None:
                raise _AlreadyClaimed
        # The commit itself may have crossed the deadline.
        local = LocalClaim(claims, owner, pending) if claims.connection is connection else None
        if expired():
            if local:
                return local.refuse(order_id, refused["reason"]), False, None
            with _transition(connection, claims):
                claims.release_unsent(order_id, owner)
                return execution.finish(connection, refused), False, None
        return pending, True, local
    except _AlreadyClaimed:
        return {**pending, "reason": "PAPER_SUBMISSION_ALREADY_CLAIMED"}, False, None
    except CoordinationUnavailable:
        if (claiming_locally and not connection.closed
                and connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE):
            try:
                absent, = connection.execute(f"""
                    SELECT NOT EXISTS (SELECT FROM {execution.INTENTS} WHERE client_order_id=%s)
                       AND NOT EXISTS (SELECT FROM {CLAIMS} WHERE client_order_id=%s)
                """, (order_id, order_id)).fetchone()
            except psycopg.Error:
                absent = False
            if absent:
                return {**pending, "status": "blocked", "reason": "PAPER_CLAIM_ROLLED_BACK"}, False, None
        return {**pending, "reason": "PAPER_COORDINATOR_UNAVAILABLE"}, False, None


def past_deadline(deadline: float) -> bool:
    return monotonic() >= deadline


class GuardedClient:
    """Delegate reads. Only the final submission helper may issue a write."""

    def __init__(self, client, guard, *, poll=True):
        self.client, self.guard, self.poll = client, guard, poll

    def __getattr__(self, name):
        return getattr(self.client, name)

    def request(self, path, **kwargs):
        if kwargs.get("order") is not None:
            raise PaperReadBlocked("RC1_AUTOMATION_HELD")
        return self.client.request(path, **kwargs)


def max_opening(client) -> bool:
    return type(client) is GuardedClient and vars(client).get("max_confirmation") is True


class LateHandoverClient(GuardedClient):
    """Only the supervised first-opening path can install the reviewed interval."""

    def __init__(self, client, guard, start: datetime):
        super().__init__(client, guard)
        self.start = start


def session_window(session: date, *, late_start=None, handover_read=False):
    calendar = closing_calendar(session)
    if not calendar.is_session(session):
        raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
    opened = calendar.session_open(session).to_pydatetime()
    if late_start is None and not handover_read:
        return opened, opened + OPENING_WINDOW
    cutoff = calendar.session_close(session).to_pydatetime() - OPENING_WINDOW
    if late_start is None:
        return opened, cutoff
    if not opened + OPENING_WINDOW <= late_start <= cutoff - OPENING_WINDOW:
        raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
    return late_start, late_start + OPENING_WINDOW


def intent_block(client) -> str | None:
    """After acquiring the dispatch locks, before writing an intent."""
    if isinstance(client, GuardedClient):
        try:
            client.opening_budget.require_available()
            client.guard()
        except PaperReadBlocked as error:
            return str(error)
    return None


def submit_order(client, deadline, order, *, claim: LocalClaim | None = None):
    """Return either a broker response or the exact durable local refusal."""
    try:
        if isinstance(client, GuardedClient):
            client.guard()
        if past_deadline(deadline):
            raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
        if max_opening(client):
            # The intent commit or final authority check may have used up the reserve.
            try:
                if order["side"] == "sell":
                    client.opening_budget.before_max_sale(deadline)
                else:
                    client.opening_budget.before_fractional_buy(deadline, posting=True)
            except PaperReadBlocked:
                raise PaperReadBlocked("RC1_AUTOMATION_HELD") from None
        if isinstance(client, GuardedClient):
            client = client.client
    except PaperReadBlocked as error:
        if claim is None or str(error) not in UNSENT_REASONS:
            raise
        try:
            return None, claim.refuse(order["client_order_id"], str(error))
        except CoordinationUnavailable:
            raise PaperReadBlocked("PAPER_COORDINATOR_UNAVAILABLE") from None
    # An identical error after entering the client must retain UNKNOWN and the claim.
    return _order_response(client, client.request("/v2/orders", order=order)), None


def check_position_identity(positions, symbol, asset_id):
    if asset_id and any((p.symbol == symbol) != (str(p.asset_id) == asset_id) for p in positions):
        raise PaperReadBlocked("PAPER_ASSET_ID_MISMATCH")


def _waiting(result):
    if result["status"] != "unknown" or not result.get("broker_order_id"):
        return False
    if result.get("broker_status") == "filled":
        if result.get("reason") not in {"PAPER_POSITION_STILL_OPEN", "PAPER_POSITION_EVIDENCE_MISMATCH"}:
            return False
        retain = Decimal(result.get("retained_shares", "0"))
        return ("remaining_shares" in result
                and retain < Decimal(result["remaining_shares"]) <= retain + Decimal(result["shares"]))
    return (result.get("reason") == "RECONCILIATION_REQUIRED"
            and result.get("broker_status") in {"accepted", "pending_new", "new", "partially_filled"})


def _interim_fill(prior, raw):
    """A premature timestamp can justify a read, never a receipt or a submission."""
    if (prior["broker_status"] in TERMINAL_BROKER_STATES or not isinstance(raw, dict)
            or raw.get("status") != "partially_filled"
            or not fill_matches_session(raw.get("filled_at"), prior["target_session"])):
        return None
    if "shares" in prior:
        from .paper_sell import SellOrder

        side, order = "sell", SellOrder.model_validate(raw)
        if not order.filled_qty < order.qty == Decimal(prior["shares"]):
            return None
    else:
        from .paper_buy import BuyOrder

        side, order = "buy", BuyOrder.model_validate(raw)
        if order.notional != Decimal(prior["notional"]) or not order.partial_below_principal():
            return None
    # Test that the timestamp alone prevented a match. Never reconcile this copy.
    if order.model_copy(update={"filled_at": None}).matches(prior, side):
        return order.evidence(prior)
    return None


def confirm_acknowledged(client, deadline, result, reconcile):
    """Only wait within the invocation that recorded a broker acknowledgement."""
    if not isinstance(client, GuardedClient) or not client.poll:
        return result
    waits = PENDING_NEW_WAITS if result.get("broker_status") == "pending_new" else (1, 2, 4, 8)
    if getattr(client, "max_confirmation", False) is True:
        # An accepted Max order may still be filling. Only look up its original ID.
        # Existing request, deadline, authority and prior evidence checks still apply.
        waits += (6, 8, 10, 12, 15, 15, 15, 15, 15)
    interim = None
    for delay in waits:
        if not _waiting(result) or monotonic() + delay >= deadline:
            break
        sleep(delay)
        try:
            client.guard()
            if past_deadline(deadline):
                break
            client.account()
            client.guard()
            if past_deadline(deadline):
                break
            raw = lookup_order(client, result["client_order_id"])
            # Max partials are durably reconciled by the same routine as the first response.
            progress = None if "intent_at" in result else _interim_fill(interim or result, raw)
            if progress is not None:
                interim = progress
                continue
            if interim and raw is not None:
                side = "sell" if "shares" in result else "buy"
                if not MarketOrder.model_validate(raw).matches(interim, side):
                    break
            interim = None
            result = reconcile(result, raw)
        except PaperReadBlocked as exc:
            return {**result, "reason": str(exc)}
        except ValidationError:
            return {**result, "reason": "PAPER_RESPONSE_INVALID"}
    if interim:
        return {**result, "reason": "PAPER_ORDER_EVIDENCE_MISMATCH"}
    return result


def check_market_and_asset(client: PaperClient, session: date, symbol: str, asset_id: str | None = None,
                           *, formation=False) -> float:
    clock_request_started = monotonic()
    clock = MarketClock.model_validate(client.request("/v2/clock"))
    if not clock.is_open or clock.timestamp.astimezone(MARKET_ZONE).date() != session:
        raise PaperReadBlocked("PAPER_MARKET_NOT_OPEN_FOR_SESSION")
    deadline = clock_request_started + (clock.next_close - clock.timestamp).total_seconds() - CLOSE_BUFFER_SECONDS
    if asset_id is not None:
        late = client.start if isinstance(client, LateHandoverClient) else None
        start, end = session_window(session, late_start=late)
        if late is not None or formation:
            from . import paper_morning

            now = paper_morning.utcnow()
            tolerance = timedelta(seconds=2) if formation else timedelta(minutes=2)
            if formation:
                start += timedelta(minutes=2)
            if (not start <= now < end or abs(clock.timestamp - now) > tolerance
                    or clock.next_close != closing_calendar(session).session_close(session).to_pydatetime()):
                raise PaperReadBlocked("PAPER_MARKET_NOT_OPEN_FOR_SESSION")
        if not start <= clock.timestamp < end:
            raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
        remaining = (end - clock.timestamp).total_seconds()
        deadline = min(deadline, clock_request_started + remaining)
    if past_deadline(deadline):
        raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")

    raw = client.request(f"/v2/assets/{symbol}")
    asset = Asset.model_validate(raw)
    if asset_id is not None and raw.get("id") != asset_id:
        raise PaperReadBlocked("PAPER_ASSET_ID_MISMATCH")
    if asset.symbol != symbol:
        raise PaperReadBlocked("PAPER_SYMBOL_MISMATCH")
    if not (asset.tradable and asset.fractionable):
        raise PaperReadBlocked("PAPER_ASSET_NOT_FRACTIONABLE_OR_TRADABLE")
    return deadline


def valid_paper_symbol(symbol: str) -> bool:
    return re.fullmatch(r"[A-Z][A-Z0-9.]{0,14}", symbol) is not None


def run_paper_session(dsn: str, execute: Callable[..., dict], *arguments,
                      simulator_reason: str = "PAPER_JOURNAL_NOT_INITIALIZED", supervised: bool = False,
                      wait_for_lock: bool = True) -> dict:
    client = client_from_environment()
    if isinstance(client, dict):
        return client
    with psycopg.connect(dsn, autocommit=True) as connection:
        if wait_for_lock:
            connection.execute("SELECT pg_advisory_lock(%s, %s)", ACCOUNT_LOCK)
        elif not connection.execute("SELECT pg_try_advisory_lock(%s, %s)", ACCOUNT_LOCK).fetchone()[0]:
            return dict(status="blocked", reason="RC1_OPENING_BUSY")
        paper, simulator = connection.execute(f"SELECT {execution.PAPER_INITIALIZED_SQL}, {execution.SIMULATOR_SQL}").fetchone()
        if simulator:
            return dict(status="blocked", reason=simulator_reason)
        if not paper:
            return dict(status="blocked", reason="PAPER_JOURNAL_NOT_INITIALIZED")
        if not supervised and paper_coordination.dedicated(connection):
            return dict(status="blocked", reason="RC1_DEDICATED_JOURNAL")
        return execute(connection, client, *arguments)


def run_paper_order(dsn: str, session: date, symbol: str, execute_order: Callable[..., dict]) -> dict:
    if not valid_paper_symbol(symbol):
        return {"status": "blocked", "reason": "PAPER_SYMBOL_INVALID"}
    return run_paper_session(dsn, execute_order, session, symbol)
