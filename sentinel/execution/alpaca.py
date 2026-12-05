"""Alpaca transport mapped onto Sentinel's fail-closed execution contract.

Transport ambiguity is never an economic rejection.  A request timeout, rate
limit or server failure can mean that an order exists at Alpaca even when the
caller did not receive a usable acknowledgement, so those outcomes remain
UNKNOWN until the deterministic client key is resolved.  Conversely, broker
evidence that positively contradicts the durable order economics is malformed
and is never accepted.
"""
from __future__ import annotations

import hashlib
import json
import logging
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Optional, Sequence
from urllib.parse import quote

from sentinel.execution.broker_cash import (
    BrokerCashActivity, BrokerCashActivityBatch, RECOGNIZED_ACTIVITY_TYPES)
from sentinel.execution.contract import (
    BrokerAccountIdentity, BrokerAccountSnapshot, BrokerCapabilities,
    BrokerCloseValuation, BrokerExactOrderLookup, BrokerFill, BrokerInstrument,
    BrokerInstrumentUnavailable,
    BrokerObservation, BrokerOrder, BrokerPosition, CommandOutcome, Completeness, ExecutionBroker,
    MalformedBrokerEvidence, OrderTerms, Side)
from sentinel.execution.guarded import BrokerAuthorityRefused, PreTransportAuthorityRefused, require_paper_submit_window
from sentinel.execution import activity_stream, broker_cash, contract, journal, submission_group
from sentinel.execution.identity import is_sentinel_key
from sentinel.execution.numeric import decimal_text
from sentinel.execution.states import CommandState, CommandState as S, TERMINAL
from sentinel.feed import calendar

log = logging.getLogger(__name__)


def require_order_transport_versions():
    """The pre-header callback is a contract with the reviewed, pinned HTTP stack."""
    import httpcore
    import httpx
    if (httpx.__version__, httpcore.__version__) != ("0.28.1", "1.0.9"):
        raise PreTransportAuthorityRefused("order transport versions lack qualified pre-header deadline checks")

PAGE_SIZE = 500
MAX_PAGES = 20
ACTIVITY_PAGE_SIZE = 100
MAX_ACTIVITY_PAGES = 20
PORTFOLIO_HISTORY_SOURCE = "alpaca_portfolio_history"
PORTFOLIO_HISTORY_QUARANTINE_SEMANTICS = "UNVALIDATED_1D_LEFT_LABEL"
ACCOUNT_LAST_EQUITY_SOURCE = "alpaca_trading_account_last_equity"
ACCOUNT_LAST_EQUITY_SEMANTICS = (
    "ALPACA_PREVIOUS_TRADING_DAY_1600_ET_LAST_EQUITY_T1_WINDOW_V1")
ACCOUNT_LAST_EQUITY_TIMESTAMP_UNIT = (
    "DERIVED_OFFICIAL_XNYS_CLOSE_EPOCH_SECONDS_NOT_A_WIRE_TIMESTAMP")
# Alpaca documents its beginning-of-day account synchronization as completing
# by 02:30 ET.  A half-hour margin makes the candidate's temporal interpretation
# explicit instead of racing the documented processing interval.
ACCOUNT_LAST_EQUITY_READY_ET = time(3, 0)

_STATUS = {
    "new": S.ACKNOWLEDGED,
    "accepted": S.ACKNOWLEDGED,
    "pending_new": S.ACKNOWLEDGED,
    "accepted_for_bidding": S.ACKNOWLEDGED,
    "held": S.ACKNOWLEDGED,
    "suspended": S.ACKNOWLEDGED,
    "stopped": S.ACKNOWLEDGED,
    "calculated": S.ACKNOWLEDGED,
    "done_for_day": S.ACKNOWLEDGED,
    "pending_replace": S.ACKNOWLEDGED,
    "replaced": S.ACKNOWLEDGED,
    "partially_filled": S.PARTIALLY_FILLED,
    "filled": S.FILLED,
    "canceled": S.CANCELLED,
    "cancelled": S.CANCELLED,
    "expired": S.CANCELLED,
    "pending_cancel": S.CANCEL_PENDING,
    "rejected": S.REJECTED,
}

ANOMALOUS_STATUSES = frozenset({"replaced", "pending_replace"})
_SIDES = {"buy": Side.BUY, "sell": Side.SELL}


class UnmappedBrokerStatus(RuntimeError):
    """Alpaca reported a lifecycle state without a certified mapping."""


class MalformedBrokerPayload(MalformedBrokerEvidence):
    """Broker evidence is contradictory or unreadable and cannot be trusted."""

    def __init__(self, message, *, raw_event=None):
        super().__init__(message)
        self.raw_event = dict(raw_event) if raw_event is not None else None


class IncompleteBrokerPayload(MalformedBrokerPayload):
    """Broker evidence is missing fields needed to establish acknowledgement."""


class MalformedOrderTerms(MalformedBrokerPayload):
    """A possible native order has unreadable or contradictory wire terms."""


def _native_order_terms(payload: dict, *, required: bool) -> OrderTerms | None:
    fields = ('type', 'time_in_force', 'order_class', 'extended_hours')
    if any(name not in payload or payload[name] is None for name in fields):
        if required:
            raise IncompleteBrokerPayload('owned order omitted native order terms')
        return None
    try:
        for name in fields[:3]:
            if type(payload[name]) is not str or (name != 'order_class' and not payload[name].strip()):
                raise ValueError(f'native {name} must be a string')
        kind = payload['type'].strip().lower()
        alias = payload.get('order_type')
        if alias is not None and (type(alias) is not str or alias.strip().lower() != kind):
            raise ValueError('native order_type alias contradicts type')
        price = payload.get('limit_price')
        if kind == 'limit' and price in (None, ''):
            if required:
                raise IncompleteBrokerPayload('owned limit order omitted limit_price')
            return None
        if price is not None:
            if type(price) is not str or not price.strip():
                raise ValueError('native limit_price must be a Decimal string or null')
            price = Decimal(price)
        native_class = payload['order_class']
        normalized_class = 'simple' if native_class == '' else native_class.strip().lower()
        return OrderTerms(kind, payload['time_in_force'].strip().lower(), price,
                          normalized_class,
                          payload['extended_hours'])
    except IncompleteBrokerPayload:
        raise
    except (TypeError, ValueError, InvalidOperation) as exc:
        raise MalformedOrderTerms(f'native order terms are invalid: {exc}') from exc


def _submit_body(*, symbol: str, client_key: str, side: Side, quantity: Decimal | None,
                 order_terms: OrderTerms, capabilities: BrokerCapabilities,
                 notional: Decimal | None = None, fractional_limit: bool = False) -> dict:
    if not isinstance(order_terms, OrderTerms):
        raise TypeError('submit requires typed OrderTerms')
    order_terms.require_owned_submission(side)
    from sentinel.execution.order_amount import OrderAmount
    amount = OrderAmount(quantity=quantity, notional=notional)
    amount.require_notional_buy(side, order_terms)
    if notional is not None:
        capabilities.require('notional_market_buys')
    if order_terms.order_type == 'limit':
        capabilities.require('protected_limit_day')
        if fractional_limit:
            capabilities.require('fractional_quantities')
        else:
            if quantity != quantity.to_integral_value():
                raise ValueError('protected LIMIT/DAY requires whole quantity')
    body = {'symbol': symbol, **amount.wire(),
            'side': 'buy' if side is Side.BUY else 'sell',
            'type': order_terms.order_type, 'time_in_force': order_terms.time_in_force,
            'client_order_id': client_key, 'order_class': order_terms.order_class,
            'extended_hours': order_terms.extended_hours}
    if order_terms.limit_price is not None:
        body['limit_price'] = decimal_text(order_terms.limit_price)
    return body


class AlpacaCredentialsRefused(BrokerAuthorityRefused):
    """Alpaca rejected credentials/authority rather than order economics."""


@dataclass(frozen=True)
class RetryableCommandOutcome(CommandOutcome):
    """UNKNOWN submit outcome that explicitly permits a guarded same-key retry.

    This is deliberately structured state rather than a magic string in
    ``detail``.  The generic recovery layer may branch on the field while the
    human detail remains non-authoritative.
    """

    retry_after_seconds: Decimal = Decimal("1")

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.state is not S.UNKNOWN:
            raise ValueError("retryable submit outcome must remain UNKNOWN")
        if (not isinstance(self.retry_after_seconds, Decimal)
                or not self.retry_after_seconds.is_finite()
                or self.retry_after_seconds < 0):
            raise ValueError("retry_after_seconds must be a finite non-negative Decimal")


def is_anomalous_status(raw: str) -> bool:
    return (raw or "").strip().lower() in ANOMALOUS_STATUSES


def map_status(raw: str) -> S:
    key = (raw or "").strip().lower()
    if key not in _STATUS:
        raise UnmappedBrokerStatus(
            f"Alpaca status {raw!r} has no certified mapping. Refusing to "
            "guess whether an order can still trade.")
    return _STATUS[key]


def _submit_outcome(order: BrokerOrder) -> CommandOutcome:
    """Translate the *returned* lifecycle, not merely HTTP 2xx, to authority."""
    raw_status = str(order.raw.get("status") or "").strip().lower()
    if order.state is S.REJECTED:
        return CommandOutcome(
            state=S.REJECTED, broker_order_id=order.broker_order_id,
            detail=f"broker rejected submitted order ({raw_status})")
    # A create response that is already cancelled, cancellation-pending,
    # stopped/suspended, or externally replaced is not acknowledgement that
    # the requested order remains under Sentinel's lifecycle.  UNKNOWN forces
    # exact-key recovery and stops the rest of the basket.
    acknowledged_statuses = frozenset({
        "new", "accepted", "pending_new", "accepted_for_bidding", "held",
        "partially_filled", "filled",
    })
    if order.external_replacement or raw_status not in acknowledged_statuses:
        return CommandOutcome(
            state=S.UNKNOWN, broker_order_id=order.broker_order_id,
            detail=("2xx submit returned a non-acknowledging lifecycle "
                    f"status {raw_status!r}; exact-key recovery required"))
    return CommandOutcome(
        state=S.ACKNOWLEDGED,
        broker_order_id=order.broker_order_id,
        detail="accepted; lifecycle reconciles separately",
        receipt=(order if order.side is Side.BUY
                 and isinstance(order.order_terms, OrderTerms)
                 and order.order_terms.order_type == "limit"
                 and order.order_terms.time_in_force == "day"
                 and order.order_terms.limit_price is not None
                 and order.order_terms.order_class == "simple"
                 and order.order_terms.extended_hours is False
                 and order.state in {S.ACKNOWLEDGED, S.PARTIALLY_FILLED, S.FILLED}
                 else None))


def _side(raw, *, where: str) -> Side:
    key = str(raw).strip().lower() if raw is not None else ""
    if key not in _SIDES:
        raise MalformedBrokerPayload(
            f"{where}: side {raw!r} is neither 'buy' nor 'sell'")
    return _SIDES[key]


def _required_dec(value, *, where: str,
                  allow_negative: bool = False) -> Decimal:
    if value is None or value == "":
        raise MalformedBrokerPayload(
            f"{where}: missing; absence is not evidence of zero")
    try:
        out = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise MalformedBrokerPayload(
            f"{where}: {value!r} is not a number") from None
    if not out.is_finite():
        raise MalformedBrokerPayload(f"{where}: {value!r} is not finite")
    if out < 0 and not allow_negative:
        raise MalformedBrokerPayload(
            f"{where}: {out} is negative in a non-negative quantity field")
    return out


def _required_bool(payload: dict, key: str, *, where: str) -> bool:
    value = payload.get(key)
    if type(value) is not bool:
        raise MalformedBrokerPayload(
            f"{where}: {key} must be an explicit boolean, got {value!r}")
    return value


def _dec(value, default: Optional[Decimal] = None) -> Optional[Decimal]:
    if value is None or value == "":
        return default
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return default


def _retry_after_seconds(resp) -> Decimal:
    raw = getattr(resp, "headers", {}).get("Retry-After")
    if raw in (None, ""):
        return Decimal("1")
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return Decimal("1")
    if not value.is_finite() or value < 0:
        return Decimal("1")
    return value


def _submit_error_detail(resp) -> str:
    """Return bounded Alpaca error evidence without trusting one wire shape."""
    text = str(getattr(resp, "text", "") or "").strip()
    try:
        payload = resp.json()
    except Exception:                                      # noqa: BLE001
        payload = None
    if isinstance(payload, dict):
        code = payload.get("code")
        message = str(payload.get("message") or "").strip()
        structured = " ".join(
            part for part in (
                f"code={code}" if code not in (None, "") else "",
                message,
            ) if part)
        if structured and structured not in text:
            text = f"{structured}; {text}" if text else structured
    return text[:500]


def _submit_error_outcome(resp) -> CommandOutcome:
    """Classify only documented create-order non-acceptance as REJECTED.

    HTTP's 4xx class is not an order lifecycle.  An undocumented status may be
    emitted by an intermediary or by a changed vendor contract after the order
    reached Alpaca, so exact-key recovery remains mandatory unless this
    endpoint's contract positively proves non-acceptance.
    """
    status = int(resp.status_code)
    detail = _submit_error_detail(resp)
    lowered = detail.lower()
    duplicate_key = (
        "duplicate" in lowered
        or (("client_order_id" in lowered or "client order id" in lowered)
            and any(token in lowered for token in (
                "unique", "already exists", "already been used"))))

    if status == 401:
        raise AlpacaCredentialsRefused(
            f"Alpaca submit credentials refused with HTTP 401: {detail}")
    if status == 429:
        retry_after = _retry_after_seconds(resp)
        return RetryableCommandOutcome(
            state=S.UNKNOWN,
            retry_after_seconds=retry_after,
            detail=("HTTP 429 rate limit; same-key retry eligible after "
                    f"{retry_after}s"))
    if status == 408:
        return CommandOutcome(
            state=S.UNKNOWN, detail="HTTP 408 transport ambiguity")
    if status == 422 and duplicate_key:
        return CommandOutcome(
            state=S.UNKNOWN,
            detail=f"duplicate key at broker: {detail}")
    if status in {403, 422}:
        headers = getattr(resp, "headers", {}) or {}
        request_id = str(
            headers.get("X-Request-ID")
            or headers.get("x-request-id") or "").strip()
        if not request_id:
            return CommandOutcome(
                state=S.UNKNOWN,
                detail=(f"HTTP {status} omitted Alpaca X-Request-ID; "
                        f"response origin/non-acceptance is unproven: {detail}"))
        return CommandOutcome(
            state=S.REJECTED,
            detail=(f"HTTP {status} documented Alpaca order refusal "
                    f"(request_id={request_id}): {detail}"))
    return CommandOutcome(
        state=S.UNKNOWN,
        detail=(f"HTTP {status} is not documented as definitive order "
                f"non-acceptance: {detail}"))


def parse_portfolio_history_close(
        payload, *, identity: BrokerAccountIdentity, requested_session: date,
        request_started_at: datetime, request_completed_at: datetime,
        query: Sequence[tuple[str, str]]) -> BrokerCloseValuation:
    """Strictly parse one *quarantined* Alpaca 1D history point.

    Alpaca documents the response timestamp as a left label and the equity as
    the value at the end of that window.  Retained examples do not establish a
    stable integer unit.  This parser consequently validates and preserves the
    integer but never converts it, maps it to ``requested_session``, or stamps a
    valuation time.  A real-account acceptance contract must do those things
    before the adapter can advertise close-valuation capability.
    """
    if not isinstance(payload, dict):
        raise MalformedBrokerPayload(
            "portfolio-history response must be an object")
    if type(requested_session) is not date:
        raise MalformedBrokerPayload(
            "portfolio-history requested session must be a date")
    if payload.get("timeframe") != "1D":
        raise MalformedBrokerPayload(
            "portfolio-history response timeframe must be exactly '1D'")
    timestamps = payload.get("timestamp")
    equities = payload.get("equity")
    if not isinstance(timestamps, list) or not isinstance(equities, list):
        raise MalformedBrokerPayload(
            "portfolio-history timestamp and equity must be arrays")
    if len(timestamps) != 1 or len(equities) != 1:
        raise MalformedBrokerPayload(
            "quarantined one-session portfolio-history query must return "
            "exactly one timestamp/equity point")
    source_timestamp = timestamps[0]
    if (isinstance(source_timestamp, bool)
            or not isinstance(source_timestamp, int)
            or source_timestamp < 1):
        raise MalformedBrokerPayload(
            "portfolio-history timestamp must be a positive opaque integer")
    equity = _required_dec(
        equities[0], where="portfolio-history close equity")
    if equity <= 0:
        raise MalformedBrokerPayload(
            "portfolio-history close equity must be positive")

    # Validate documented parallel numeric series when they are present, even
    # though Sentinel must never use Alpaca's P/L or percentage calculation as
    # its own performance arithmetic.
    for key in ("profit_loss", "profit_loss_pct"):
        if key not in payload:
            continue
        series = payload[key]
        if not isinstance(series, list) or len(series) != 1:
            raise MalformedBrokerPayload(
                f"portfolio-history {key} must parallel the one equity point")
        _required_dec(
            series[0], where=f"portfolio-history {key}",
            allow_negative=True)
    if "base_value" in payload and payload["base_value"] is not None:
        _required_dec(payload["base_value"], where="portfolio-history base_value")

    try:
        return BrokerCloseValuation(
            identity=identity, requested_session=requested_session,
            equity=equity, source_timestamp=source_timestamp,
            source_timeframe="1D", source=PORTFOLIO_HISTORY_SOURCE,
            semantics=PORTFOLIO_HISTORY_QUARANTINE_SEMANTICS,
            request_started_at=_required_aware_ts(
                request_started_at, where="portfolio-history request start"),
            request_completed_at=_required_aware_ts(
                request_completed_at,
                where="portfolio-history request completion"),
            query=tuple(query), source_timestamp_unit=None, valuation_at=None,
            raw=dict(payload))
    except (TypeError, ValueError) as exc:
        raise MalformedBrokerPayload(
            f"portfolio-history typed evidence is invalid: {exc}") from exc


@dataclass(frozen=True)
class AlpacaMarketClock:
    timestamp: datetime
    is_open: bool
    next_open: datetime
    next_close: datetime


class AlpacaExecutionBroker(ExecutionBroker):
    """One Alpaca REST transport with separately admitted LIVE operation."""

    capabilities = BrokerCapabilities(
        stable_client_key=True,
        single_order_cancel=True,
        complete_order_pagination=True,
        recent_fill_history=True,
        instrument_identity=True,
        pre_submit_instrument_revalidation=True,
        account_bound_observation=True,
        fractional_quantities=True,
        minimum_quantity_increment=Decimal("0.000000001"),
        market_on_open=False,
        regular_session_open_prices=True,
        regular_session_quote_prices=True,
        protected_limit_day=True,
    )
    certification_name = "alpaca"
    # Method presence is deliberately not production authority.  These flags
    # let the NAS acceptance harness distinguish an implemented read-only
    # candidate from a capability that has actually passed the bound paper
    # account test and may cross the production guard.
    candidate_previous_session_close_valuation = True
    previous_session_close_nas_accepted = False

    def __init__(self, *, api_key: str, secret_key: str, base_url: str,
                 resolve_security_id=None, to_broker_symbol=None,
                 from_broker_symbol=None, http_provider=None,
                 clock_provider=None, live_admission=None) -> None:
        from sentinel.config import assert_paper_url, trading_endpoint
        from sentinel.trading_environment import TradingEnvironment
        endpoint = trading_endpoint(base_url)
        if endpoint.environment is TradingEnvironment.PAPER:
            assert_paper_url(base_url)
            if live_admission is not None:
                raise BrokerAuthorityRefused("LIVE admission cannot authorize PAPER transport")
        elif live_admission is None:
            # Preserve the explicit refusal type for direct unadmitted callers.
            assert_paper_url(base_url)
        self.api_key = api_key
        self.secret_key = secret_key
        self.base_url = endpoint.base_url
        self._trading_endpoint = endpoint
        self._live_admission = live_admission
        self.certification_name = endpoint.broker_namespace
        self._observation_clients = ContextVar("alpaca_observation_clients", default=None)
        self._http_provider = http_provider
        self._clock_provider = (
            clock_provider or (lambda: datetime.now(timezone.utc)))
        self._resolve = resolve_security_id or (lambda symbol: symbol)
        self._to_symbol = to_broker_symbol or (lambda s: s.replace("-", "."))
        self._from_symbol = (from_broker_symbol
                             or (lambda s: s.replace(".", "-")))
        self._require_transport_authority()

    @property
    def environment(self):
        return self._trading_endpoint.environment

    @property
    def broker_namespace(self) -> str:
        return self._trading_endpoint.broker_namespace

    @property
    def live_admission(self):
        return self._live_admission

    def _require_transport_authority(
            self, *, operation="READ", command_key=None, terms=None,
            instrument=None, side=None, quantity=None, notional=None, broker_order_id=None):
        """Revalidate the selected origin and current LIVE admission per request."""
        from sentinel.config import trading_endpoint
        from sentinel.trading_environment import TradingEnvironment
        endpoint = trading_endpoint(self.base_url)
        if endpoint != self._trading_endpoint:
            raise BrokerAuthorityRefused("Alpaca transport origin changed after construction")
        if endpoint.environment is TradingEnvironment.PAPER:
            if self._live_admission is not None:
                raise BrokerAuthorityRefused("LIVE admission entered PAPER transport")
            if operation == "SUBMIT":
                require_paper_submit_window(self, client_key=command_key, side=side, instrument=instrument,
                                            quantity=quantity, terms=terms, notional=notional)
            return None
        from sentinel.authority.live import require_live_adapter_admission
        try:
            verified = require_live_adapter_admission(
                self._live_admission, base_url=endpoint.base_url,
                required_operation=operation)
        except Exception as exc:
            raise BrokerAuthorityRefused("fresh LIVE transport admission refused") from exc
        if operation in {"SUBMIT", "CANCEL"}:
            from sentinel.execution.live_transport import require_live_mutation_permit
            require_live_mutation_permit(
                self, operation=operation, command_key=command_key, terms=terms,
                instrument=instrument, side=side, quantity=quantity,
                broker_order_id=broker_order_id,
                certificate_sha256=verified.sha256)
        return verified

    @property
    def _httpx(self):
        if self._http_provider is not None:
            return self._http_provider()
        import httpx  # noqa: PLC0415
        return httpx

    def _headers(self) -> dict:
        return {"APCA-API-KEY-ID": self.api_key,
                "APCA-API-SECRET-KEY": self.secret_key}

    def _now(self) -> datetime:
        return _required_aware_ts(
            self._clock_provider(), where="Alpaca observation clock")

    @asynccontextmanager
    async def _observation_scope(self, *, timeout=None, trace=None):
        async with AsyncExitStack() as stack:
            token = self._observation_clients.set((stack, [], timeout, trace))
            try:
                yield
            finally:
                self._observation_clients.reset(token)

    @asynccontextmanager
    async def _read_client(self, timeout):
        scope = self._observation_clients.get()
        if scope is None:
            async with self._httpx.AsyncClient(timeout=timeout) as client:
                yield client
            return
        stack, clients, limit, _ = scope
        if not clients:
            clients.append(await stack.enter_async_context(self._httpx.AsyncClient(
                timeout=min(timeout, limit) if limit is not None else timeout)))
        yield clients[0]

    async def _get(self, path: str, params: Optional[dict] = None):
        async with self._read_client(20.0) as client:
            self._require_transport_authority()
            scope = self._observation_clients.get()
            diagnostic = {'extensions': {'trace': scope[3]}} if scope is not None and scope[3] is not None else {}
            resp = await client.get(
                f"{self.base_url}{path}", headers=self._headers(),
                params=params or {}, **diagnostic)
            if resp.status_code in (401, 403):
                raise AlpacaCredentialsRefused(
                    f"Alpaca read authority refused with HTTP {resp.status_code}")
            resp.raise_for_status()
            return resp.json()

    async def identify_account(self) -> BrokerAccountIdentity:
        return self._account_identity(await self._get("/v2/account"),
                                      broker=self.broker_namespace)

    async def opening_prices(self, *, session: date, instruments):
        import httpx
        from datetime import timedelta
        from sentinel.feed import calendar
        from sentinel.execution.opening_prices import (
            QUOTE_ENDPOINT, FEED, OpeningPriceNotReady, OpeningPriceUnavailable, parse_quotes)
        self.capabilities.require("regular_session_open_prices")
        opened, closed = calendar.session_window(session)
        now = self._now()
        if now < opened:
            raise OpeningPriceNotReady('regular session has not opened')
        if not opened <= now < min(closed, opened + timedelta(minutes=10)):
            raise OpeningPriceUnavailable('regular quote acquisition window has expired')
        if (not instruments or len(instruments) > 40
                or any(sid != item.security_id for sid, item in instruments.items())
                or len({item.symbol for item in instruments.values()}) != len(instruments)):
            raise OpeningPriceUnavailable("invalid opening-price instrument request")
        broker_symbols = {sid: self._to_symbol(item.symbol) for sid, item in instruments.items()}
        if (len(set(broker_symbols.values())) != len(instruments)
                or any(not symbol or self._from_symbol(symbol) != instruments[sid].symbol
                       for sid, symbol in broker_symbols.items())):
            raise OpeningPriceUnavailable("ambiguous opening-price broker symbols")
        try:
            async with self._httpx.AsyncClient(timeout=20.0) as client:
                self._require_transport_authority()
                resp = await client.get(QUOTE_ENDPOINT, headers=self._headers(), params={
                    "symbols": ",".join(sorted(broker_symbols.values())),
                    "feed": FEED})
                if resp.status_code in (401, 403):
                    raise AlpacaCredentialsRefused(
                        f"Alpaca opening data authority refused with HTTP {resp.status_code}")
                resp.raise_for_status()
                try:
                    payload = resp.json(parse_float=Decimal)
                except (ValueError, TypeError) as exc:
                    raise OpeningPriceUnavailable("opening bar response is malformed") from exc
        except httpx.RequestError as exc:
            raise OpeningPriceNotReady("opening data read is temporarily unavailable") from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 429 or exc.response.status_code >= 500:
                raise OpeningPriceNotReady("opening data service is temporarily unavailable") from exc
            raise
        return parse_quotes(payload, session=session, instruments=instruments,
                          observed_at=self._now(), broker_symbols=broker_symbols)

    async def account_snapshot(self) -> BrokerAccountSnapshot:
        payload = await self._get("/v2/account")
        identity = self._account_identity(payload, broker=self.broker_namespace)
        snapshot = BrokerAccountSnapshot(
            identity=identity,
            equity=_required_dec(payload.get("equity"), where="account equity"),
            cash=_required_dec(payload.get("cash"), where="account cash",
                               allow_negative=True),
            buying_power=_required_dec(
                payload.get("buying_power"), where="account buying power",
                allow_negative=True),
            multiplier=_required_dec(
                payload.get("multiplier"), where="account multiplier"),
            status=str(payload.get("status") or ""),
            trading_blocked=_required_bool(
                payload, "trading_blocked", where="account"),
            account_blocked=_required_bool(
                payload, "account_blocked", where="account"),
            trade_suspended_by_user=_required_bool(
                payload, "trade_suspended_by_user", where="account"))
        from sentinel.trading_environment import TradingEnvironment
        if self.environment is TradingEnvironment.LIVE:
            from dataclasses import replace
            from sentinel.execution.live_native_funding import parse_alpaca_funding_facts
            snapshot = replace(snapshot, native_funding=parse_alpaca_funding_facts(
                payload, account=snapshot, base_url=self.base_url, observed_at=self._now()))
        return snapshot

    async def account_close_valuation(
            self, *, session: date) -> BrokerCloseValuation:
        """Read the official previous-session close field as a NAS candidate.

        Alpaca defines ``/v2/account.last_equity`` as the previous trading
        day's equity at 16:00 ET.  That definition identifies one XNYS close
        only while ``session`` is the session immediately before the next XNYS
        session.  The read is therefore accepted only from 03:00 ET on that
        next session date (after the documented BOD synchronization window)
        until, but not including, that session's own official close.  Both
        account reads must preserve native identity and the exact field value.

        The account field carries no native timestamp.  ``source_timestamp``
        is consequently the explicitly labelled *derived* official XNYS close,
        never represented as an Alpaca wire label.  Capability remains false
        until this candidate passes the bound paper-account NAS acceptance.
        """
        if type(session) is not date:
            raise MalformedBrokerPayload(
                "last-equity requested session must be a date")
        from sentinel.feed import calendar  # noqa: PLC0415
        from zoneinfo import ZoneInfo       # noqa: PLC0415

        _opened, official_close = calendar.session_window(session)
        official_close_et = official_close.astimezone(
            ZoneInfo(calendar.EXCHANGE_TZ))
        if official_close_et.timetz().replace(tzinfo=None) != time(16, 0):
            raise MalformedBrokerPayload(
                "Alpaca documents last_equity at 16:00 ET, which does not "
                "establish the official close NAV for an XNYS half-day")
        next_session = date.fromisoformat(calendar.next_session(session))
        _next_open, next_close = calendar.session_window(next_session)
        ready_at = datetime.combine(
            next_session, ACCOUNT_LAST_EQUITY_READY_ET,
            tzinfo=ZoneInfo(calendar.EXCHANGE_TZ))

        def require_read_window(observed_at: datetime, *, where: str) -> None:
            observed = _required_aware_ts(observed_at, where=where)
            if observed < ready_at.astimezone(timezone.utc):
                raise MalformedBrokerPayload(
                    "Alpaca last_equity is not mature for the requested "
                    f"session until {ready_at.isoformat()}")
            if observed >= next_close.astimezone(timezone.utc):
                raise MalformedBrokerPayload(
                    "Alpaca last_equity no longer has an unambiguous T+1 "
                    "mapping to the requested session; read before the next "
                    f"XNYS close {next_close.isoformat()}")

        request_started_at = self._now()
        require_read_window(
            request_started_at, where="last-equity request start")
        before = await self._get("/v2/account")
        identity_before = self._account_identity(before, broker=self.broker_namespace)
        native_before = str(before.get("id") or "").strip()
        if not native_before:
            raise MalformedBrokerPayload(
                "Alpaca account payload has no native id for last-equity "
                "identity bracketing")
        equity_before = _required_dec(
            before.get("last_equity"), where="account last_equity")
        if equity_before <= 0:
            raise MalformedBrokerPayload(
                "account last_equity must be positive")

        after = await self._get("/v2/account")
        identity_after = self._account_identity(after, broker=self.broker_namespace)
        native_after = str(after.get("id") or "").strip()
        equity_after = _required_dec(
            after.get("last_equity"), where="account last_equity")
        request_completed_at = self._now()
        require_read_window(
            request_completed_at, where="last-equity request completion")
        if ((identity_before.broker, identity_before.account_id, native_before)
                != (identity_after.broker, identity_after.account_id,
                    native_after)):
            raise MalformedBrokerPayload(
                "Alpaca account identity changed around last-equity read")
        if equity_before != equity_after:
            raise MalformedBrokerPayload(
                "Alpaca last_equity changed inside the identity-stable read "
                f"bracket: {equity_before} -> {equity_after}")

        official_close_utc = official_close.astimezone(timezone.utc)
        query = (
            ("endpoint", "/v2/account"),
            ("field", "last_equity"),
            ("read_not_before", ready_at.isoformat()),
            ("read_before", next_close.isoformat()),
            ("source_session", session.isoformat()),
        )
        try:
            return BrokerCloseValuation(
                identity=identity_before,
                requested_session=session,
                equity=equity_before,
                source_timestamp=int(official_close_utc.timestamp()),
                source_timeframe="PREVIOUS_TRADING_DAY_1600_ET",
                source=ACCOUNT_LAST_EQUITY_SOURCE,
                semantics=ACCOUNT_LAST_EQUITY_SEMANTICS,
                request_started_at=request_started_at,
                request_completed_at=request_completed_at,
                query=query,
                source_timestamp_unit=ACCOUNT_LAST_EQUITY_TIMESTAMP_UNIT,
                valuation_at=official_close_utc,
                raw={
                    "before": dict(before),
                    "after": dict(after),
                    "native_source_timestamp": None,
                    "derived_valuation_at": official_close_utc.isoformat(),
                },
            )
        except (TypeError, ValueError) as exc:
            raise MalformedBrokerPayload(
                f"last-equity typed evidence is invalid: {exc}") from exc

    async def portfolio_history_close_probe(
            self, *, session: date) -> BrokerCloseValuation:
        """Retain the raw 1D REST fallback as a diagnostic-only probe.

        Its integer label remains intentionally opaque and the result has no
        accepted valuation time.  This endpoint is not silently substituted
        for ``last_equity`` when the explicit T+1 window is unavailable.
        """
        if type(session) is not date:
            raise MalformedBrokerPayload(
                "portfolio-history session must be a date")
        from sentinel.feed import calendar  # noqa: PLC0415

        opened, closed = calendar.session_window(session)
        params = {
            "start": opened.isoformat(),
            "end": closed.isoformat(),
            "timeframe": "1D",
            "intraday_reporting": "market_hours",
            "cashflow_types": "ALL",
        }
        query = tuple(sorted((key, str(value))
                             for key, value in params.items()))

        identity_before = await self.identify_account()
        request_started_at = self._now()
        payload = await self._get("/v2/account/portfolio/history", params)
        request_completed_at = self._now()
        identity_after = await self.identify_account()
        if ((identity_before.broker, identity_before.account_id)
                != (identity_after.broker, identity_after.account_id)):
            raise MalformedBrokerPayload(
                "Alpaca account identity changed around portfolio-history read: "
                f"{identity_before.broker}/{identity_before.account_id} -> "
                f"{identity_after.broker}/{identity_after.account_id}")
        return parse_portfolio_history_close(
            payload, identity=identity_before, requested_session=session,
            request_started_at=request_started_at,
            request_completed_at=request_completed_at, query=query)

    @staticmethod
    def _account_identity(payload: dict, *, broker="alpaca") -> BrokerAccountIdentity:
        if not isinstance(payload, dict):
            raise MalformedBrokerPayload("account payload must be an object")
        account_id = str(payload.get("id") or "") if broker == "alpaca-live" else str(
            payload.get("account_number") or payload.get("id") or "")
        if broker == "alpaca-live":
            from uuid import UUID
            try:
                parsed = UUID(account_id)
            except (ValueError, TypeError, AttributeError) as exc:
                raise MalformedBrokerPayload("LIVE account requires its native UUID") from exc
            if str(parsed) != account_id or parsed.int == 0:
                raise MalformedBrokerPayload("LIVE account requires an exact nonzero native UUID")
        if not account_id:
            raise MalformedBrokerPayload(
                "account payload has no account_number or id")
        return BrokerAccountIdentity(
            broker=broker, account_id=account_id, raw=payload)

    async def resolve_instrument(self, *, security_id: str,
                                 symbol: str) -> BrokerInstrument:
        instrument, _ = await self.resolve_instrument_and_rules(security_id=security_id, symbol=symbol)
        return instrument

    async def resolve_instrument_and_rules(self, *, security_id: str, symbol: str):
        from sentinel.execution.contract import BrokerAssetRules

        broker_symbol = self._to_symbol(symbol)
        payload = await self._get(
            f"/v2/assets/{quote(broker_symbol, safe='')}")
        if not isinstance(payload, dict):
            raise MalformedBrokerPayload(
                f"asset lookup for {symbol!r} must return an object")
        returned_symbol = str(payload.get("symbol") or "")
        asset_id = str(payload.get("id") or "")
        if not returned_symbol or not asset_id:
            raise MalformedBrokerPayload(
                f"asset lookup for {symbol!r} omitted symbol or stable asset id")
        instrument = self._instrument(returned_symbol, asset_id)
        if instrument.security_id != str(security_id):
            raise MalformedBrokerPayload(
                f"asset {returned_symbol!r}/{asset_id} resolves to permanent "
                f"security {instrument.security_id!r}, not requested "
                f"{security_id!r}")
        status = str(payload.get("status") or "").lower()
        tradable = payload.get("tradable")
        if status != "active" or tradable is not True:
            issue = "not active" if status != "active" else "not tradable"
            detail = f"asset {returned_symbol!r} is {issue}"
            if (self.broker_namespace == "alpaca" and status in {"active", "inactive"}
                    and type(tradable) is bool):
                raise BrokerInstrumentUnavailable(instrument, detail)
            raise MalformedBrokerPayload(detail)
        eligible = payload.get("fractionable")
        rules = BrokerAssetRules(instrument, self._now(), eligible) if type(eligible) is bool else None
        return instrument, rules

    async def market_clock(self) -> AlpacaMarketClock:
        payload = await self._get("/v2/clock")
        if not isinstance(payload, dict):
            raise MalformedBrokerPayload(
                "market clock payload must be an object")
        return AlpacaMarketClock(
            timestamp=_required_aware_ts(
                payload.get("timestamp"), where="market clock timestamp"),
            is_open=_required_bool(payload, "is_open", where="market clock"),
            next_open=_required_aware_ts(
                payload.get("next_open"), where="market clock next_open"),
            next_close=_required_aware_ts(
                payload.get("next_close"), where="market clock next_close"))

    async def asset_rules(self, *, instrument: BrokerInstrument):
        from sentinel.execution.contract import BrokerAssetRules
        if not instrument.broker_id:
            raise MalformedBrokerPayload("asset rules require a native asset id")
        payload = await self._get(f"/v2/assets/{quote(instrument.broker_id, safe='')}")
        if not isinstance(payload, dict) or payload.get("id") != instrument.broker_id:
            raise MalformedBrokerPayload("current asset trading rules are absent or malformed")
        current = self._instrument(str(payload.get("symbol") or ""), payload["id"])
        if current != instrument:
            raise MalformedBrokerPayload("asset rules changed native or permanent identity")
        if payload.get("tradable") is not True or payload.get("status") != "active":
            if (self.broker_namespace == "alpaca" and payload.get("status") in {"active", "inactive"}
                    and type(payload.get("tradable")) is bool):
                raise BrokerInstrumentUnavailable(current, "asset is inactive or not tradable")
            raise MalformedBrokerPayload("current asset trading rules are absent or malformed")
        if type(payload.get("fractionable")) is not bool:
            raise MalformedBrokerPayload("current fractional eligibility is absent or malformed")
        return BrokerAssetRules(current, self._now(), payload["fractionable"])

    async def account_cash_activities(
            self, *, after: datetime,
            through: datetime) -> BrokerCashActivityBatch:
        floor = _required_aware_ts(after, where="cash activity lower boundary")
        upper = _required_aware_ts(
            through, where="cash activity upper boundary")
        if floor > upper:
            raise MalformedBrokerPayload(
                "cash activity lower boundary is later than upper boundary")
        activities: list[BrokerCashActivity] = []
        seen_ids: set[str] = set()
        page_token: Optional[str] = None
        last_id: Optional[str] = None
        for _page in range(MAX_ACTIVITY_PAGES):
            params = {
                # REO is the Activity SSE code; legacy Trading REST uses REORG.
                "activity_types": ",".join(sorted(RECOGNIZED_ACTIVITY_TYPES - {"REO"})),
                "after": floor.isoformat(),
                "until": upper.isoformat(),
                "direction": "asc",
                "page_size": ACTIVITY_PAGE_SIZE,
            }
            if page_token:
                params["page_token"] = page_token
            page = await self._get("/v2/account/activities", params)
            if not isinstance(page, list):
                raise MalformedBrokerPayload(
                    "account-activities response must be an array")
            if len(page) > ACTIVITY_PAGE_SIZE:
                raise MalformedBrokerPayload(
                    f"account-activities page contains {len(page)} rows for "
                    f"limit {ACTIVITY_PAGE_SIZE}")
            if not page:
                return BrokerCashActivityBatch(
                    activities=tuple(activities), processed_through=upper,
                    completeness=Completeness.COMPLETE,
                    last_activity_id=last_id)
            page_ids: list[str] = []
            for item in page:
                if not isinstance(item, dict):
                    raise MalformedBrokerPayload(
                        "account-activities page contains a non-object row")
                activity_id = str(item.get("id") or "").strip()
                if not activity_id:
                    raise MalformedBrokerPayload(
                        "account activity row has no native activity id")
                if activity_id in seen_ids:
                    raise MalformedBrokerPayload(
                        "account-activities pagination repeated native id "
                        f"{activity_id}")
                activity_type = str(
                    item.get("activity_type") or "").upper()
                if activity_type not in RECOGNIZED_ACTIVITY_TYPES:
                    raise MalformedBrokerPayload(
                        f"account activity {activity_id} returned unexpected "
                        f"type {activity_type!r}")
                try:
                    activity_date = date.fromisoformat(
                        str(item.get("date") or "")[:10])
                except ValueError:
                    raise MalformedBrokerPayload(
                        f"account activity {activity_id} has invalid date "
                        f"{item.get('date')!r}") from None
                amount = _required_dec(
                    item.get("net_amount"),
                    where=f"account activity {activity_id} net_amount",
                    allow_negative=True)
                seen_ids.add(activity_id)
                page_ids.append(activity_id)
                last_id = activity_id
                activities.append(BrokerCashActivity(
                    activity_id=activity_id, activity_type=activity_type,
                    activity_date=activity_date, net_amount=amount, raw=item))
            if len(page) < ACTIVITY_PAGE_SIZE:
                return BrokerCashActivityBatch(
                    activities=tuple(activities), processed_through=upper,
                    completeness=Completeness.COMPLETE,
                    last_activity_id=last_id)
            next_token = page_ids[-1]
            if not next_token or next_token == page_token:
                return BrokerCashActivityBatch(
                    activities=tuple(activities), processed_through=upper,
                    completeness=Completeness.TRUNCATED,
                    last_activity_id=last_id)
            page_token = next_token
        log.warning(
            "sentinel: account-activity recovery hit the %d-page cap; "
            "reporting TRUNCATED", MAX_ACTIVITY_PAGES)
        return BrokerCashActivityBatch(
            activities=tuple(activities), processed_through=upper,
            completeness=Completeness.TRUNCATED,
            last_activity_id=last_id)

    async def observe(self) -> BrokerObservation:
        async with self._observation_scope():
            return await self._observe_snapshot()

    async def observe_with_terminal_recovery(
            self, *, submitted_after: datetime,
            processed_through: datetime) -> BrokerObservation:
        floor = _required_aware_ts(
            submitted_after, where="terminal recovery floor")
        checkpoint = _required_aware_ts(
            processed_through, where="processed terminal watermark")
        recovery_through = datetime.now(timezone.utc)
        if recovery_through < checkpoint:
            raise MalformedBrokerPayload(
                "terminal recovery clock is behind the durable processed "
                f"watermark ({recovery_through.isoformat()} < "
                f"{checkpoint.isoformat()}); refusing to skip broker history")
        async with self._observation_scope():
            return await self._observe_snapshot(
                terminal_floor=floor, recovery_through=recovery_through)

    async def _observe_snapshot(
            self, *, terminal_floor: Optional[datetime] = None,
            recovery_through: Optional[datetime] = None) -> BrokerObservation:
        # Account identity is part of the snapshot, not an adjacent fact. Check
        # it around each major phase so an A->B->A routing/credential flip is
        # detected before any observation can reach the journal.
        observation_started_at = datetime.now(timezone.utc)
        account_before = await self.identify_account()
        opened, complete_open_a = await self._list_open_orders()
        terminal_a: list[BrokerOrder] = []
        complete_terminal_a = True
        if terminal_floor is not None:
            terminal_a, complete_terminal_a = await self._list_closed_orders(
                floor=terminal_floor, through=recovery_through)
        account_after_orders = await self.identify_account()
        positions_a = await self._list_positions()
        account_after_positions_a = await self.identify_account()
        reopened, complete_open_b = await self._list_open_orders()
        terminal_b: list[BrokerOrder] = []
        complete_terminal_b = True
        if terminal_floor is not None:
            terminal_b, complete_terminal_b = await self._list_closed_orders(
                floor=terminal_floor, through=recovery_through)
        account_after_orders_b = await self.identify_account()
        # Alpaca's position view may lag a partial-fill update already visible
        # in both order reads.  Re-read positions after the stable order pair;
        # disagreement is an amber inconsistent snapshot, never unexplained
        # foreign activity or permission to mutate.
        positions_b = await self._list_positions()
        account_after_positions_b = await self.identify_account()
        accounts = (
            account_before, account_after_orders,
            account_after_positions_a, account_after_orders_b,
            account_after_positions_b)
        identity_keys = {(item.broker, item.account_id) for item in accounts}
        if len(identity_keys) != 1:
            raise MalformedBrokerPayload(
                "Alpaca account identity changed during one broker observation: "
                + ", ".join(f"{b}/{a}" for b, a in sorted(identity_keys)))
        orders, merged_a = _merge_order_sets(opened, terminal_a)
        recheck, merged_b = _merge_order_sets(reopened, terminal_b)
        completeness = Completeness.COMPLETE
        if not (complete_open_a and complete_open_b
                and complete_terminal_a and complete_terminal_b):
            completeness = Completeness.TRUNCATED
        elif (not merged_a or not merged_b
              or _fingerprint(recheck) != _fingerprint(orders)
              or _position_fingerprint(positions_b)
              != _position_fingerprint(positions_a)):
            completeness = Completeness.INCONSISTENT
        return BrokerObservation(
            observed_at=datetime.now(timezone.utc),
            started_at=observation_started_at, orders=tuple(recheck),
            positions=tuple(positions_b), completeness=completeness,
            terminal_recovery_through=recovery_through,
            account_identity=account_before)

    async def _list_open_orders(self):
        out: list[BrokerOrder] = []
        seen_ids: set[str] = set()
        before_order_id: Optional[str] = None
        for _page in range(MAX_PAGES):
            params = {"status": "open", "limit": PAGE_SIZE,
                      "direction": "desc"}
            if before_order_id:
                params["before_order_id"] = before_order_id
            page = await self._get("/v2/orders", params)
            if not isinstance(page, list):
                raise MalformedBrokerPayload(
                    "open-order response must be an array")
            if len(page) > PAGE_SIZE:
                raise MalformedBrokerPayload(
                    f"open-order page contains {len(page)} rows for limit "
                    f"{PAGE_SIZE}")
            if not page:
                return out, True
            page_ids: list[str] = []
            for item in page:
                if not isinstance(item, dict):
                    raise MalformedBrokerPayload(
                        "open-order page contains a non-object row")
                order_id = str(item.get("id") or "").strip()
                if not order_id:
                    raise MalformedBrokerPayload(
                        "open-order row has no broker order id")
                if order_id in seen_ids:
                    raise MalformedBrokerPayload(
                        f"open-order pagination repeated broker id {order_id}")
                seen_ids.add(order_id)
                page_ids.append(order_id)
                out.append(self._to_order(item))
            if len(page) < PAGE_SIZE:
                return out, True
            next_cursor = page_ids[-1]
            if not next_cursor or next_cursor == before_order_id:
                return out, False
            before_order_id = next_cursor
        log.warning(
            "sentinel: open order list hit the %d-page cap; reporting "
            "TRUNCATED rather than assuming completeness", MAX_PAGES)
        return out, False

    async def _list_closed_orders(self, *, floor: datetime,
                                  through: datetime):
        floor = _required_aware_ts(floor, where="terminal recovery floor")
        through = _required_aware_ts(
            through, where="terminal recovery upper boundary")
        if floor > through:
            raise MalformedBrokerPayload(
                "terminal recovery floor is later than its captured upper "
                "boundary")
        out: list[BrokerOrder] = []
        seen_ids: set[str] = set()
        before_order_id: Optional[str] = None
        previous_submitted: Optional[datetime] = None
        for _page in range(MAX_PAGES):
            params = {"status": "closed", "limit": PAGE_SIZE,
                      "direction": "desc"}
            if before_order_id:
                params["before_order_id"] = before_order_id
            page = await self._get("/v2/orders", params)
            if not isinstance(page, list):
                raise MalformedBrokerPayload(
                    "closed-order response must be an array")
            if len(page) > PAGE_SIZE:
                raise MalformedBrokerPayload(
                    f"closed-order page contains {len(page)} rows for limit "
                    f"{PAGE_SIZE}")
            if not page:
                return out, True
            page_ids: list[str] = []
            oldest: Optional[datetime] = None
            for item in page:
                if not isinstance(item, dict):
                    raise MalformedBrokerPayload(
                        "closed-order page contains a non-object row")
                order_id = str(item.get("id") or "").strip()
                if not order_id:
                    raise MalformedBrokerPayload(
                        "closed-order row has no broker order id")
                if order_id in seen_ids:
                    raise MalformedBrokerPayload(
                        "closed-order pagination repeated broker id "
                        f"{order_id}")
                seen_ids.add(order_id)
                page_ids.append(order_id)
                submitted = _required_aware_ts(
                    item.get("submitted_at"),
                    where=f"closed order {order_id} submitted_at")
                if (previous_submitted is not None
                        and submitted > previous_submitted):
                    raise MalformedBrokerPayload(
                        "closed-order pagination is not descending by "
                        f"submitted_at at broker order {order_id}")
                previous_submitted = submitted
                oldest = submitted
                if floor <= submitted <= through:
                    out.append(self._to_order(item))
            if len(page) < PAGE_SIZE:
                return out, True
            if oldest is not None and oldest < floor:
                return out, True
            next_cursor = page_ids[-1]
            if not next_cursor or next_cursor == before_order_id:
                return out, False
            before_order_id = next_cursor
        log.warning(
            "sentinel: closed-order recovery hit the %d-page cap before "
            "crossing %s; reporting TRUNCATED",
            MAX_PAGES, floor.isoformat())
        return out, False

    async def _list_positions(self):
        payload = await self._get("/v2/positions")
        if not isinstance(payload, list):
            raise MalformedBrokerPayload(
                "positions response must be an array")
        out: list[BrokerPosition] = []
        seen_security_ids: set[str] = set()
        for p in payload:
            if not isinstance(p, dict):
                raise MalformedBrokerPayload(
                    "positions response contains a non-object row")
            symbol = str(p.get("symbol") or "")
            qty = _required_dec(
                p.get("qty"), allow_negative=True,
                where=f"position {p.get('symbol')} qty")
            instrument = self._instrument(symbol, p.get("asset_id"))
            if instrument.security_id in seen_security_ids:
                raise MalformedBrokerPayload(
                    "positions response repeats permanent security "
                    f"{instrument.security_id}")
            seen_security_ids.add(instrument.security_id)
            out.append(BrokerPosition(instrument=instrument, quantity=qty))
        return out

    def _instrument(self, symbol: str, asset_id=None, *, as_of=None
                    ) -> BrokerInstrument:
        system_symbol = self._from_symbol(symbol)
        try:
            security_id = self._resolve(system_symbol, as_of)
        except TypeError:
            security_id = self._resolve(system_symbol)
        if security_id is None or not str(security_id).strip():
            raise MalformedBrokerPayload(
                f"instrument {symbol!r} has no permanent security identity")
        return BrokerInstrument(
            security_id=str(security_id), symbol=system_symbol,
            broker_id=str(asset_id) if asset_id else None)

    def _to_order(self, payload: dict) -> BrokerOrder:
        if not isinstance(payload, dict):
            raise MalformedBrokerPayload("order payload must be an object")
        symbol = str(payload.get("symbol") or "")
        raw_status = str(payload.get("status") or "")
        replaced_by = (str(payload["replaced_by"]).strip()
                       if payload.get("replaced_by") else None)
        replaces = (str(payload["replaces"]).strip()
                    if payload.get("replaces") else None)
        externally_replaced = bool(
            is_anomalous_status(raw_status) or replaced_by or replaces)
        if externally_replaced:
            log.warning(
                "sentinel: order %s reports %r; Sentinel never replaces "
                "orders, so external replacement remains blocking",
                payload.get("id"), raw_status)
        filled_quantity = _required_dec(
            payload.get("filled_qty"), where=f"order {payload.get('id')} filled_qty")
        state = map_status(raw_status)
        if state is S.ACKNOWLEDGED and filled_quantity > 0:
            state = S.PARTIALLY_FILLED
        return BrokerOrder(
            broker_order_id=str(payload.get("id") or ""),
            client_key=payload.get("client_order_id") or None,
            instrument=self._instrument(
                symbol, payload.get("asset_id"),
                as_of=str(payload.get("submitted_at") or "")[:10] or None),
            side=_side(
                payload.get("side"), where=f"order {payload.get('id')} side"),
            state=state,
            quantity=(_required_dec(payload.get("qty"), where=f"order {payload.get('id')} qty")
                      if payload.get("qty") is not None or payload.get("notional") is None else None),
            notional=(_required_dec(payload.get("notional"), where=f"order {payload.get('id')} notional")
                      if payload.get("notional") is not None else None),
            filled_quantity=filled_quantity,
            filled_average_price=(
                _required_dec(
                    payload.get("filled_avg_price"),
                    where=f"order {payload.get('id')} filled_avg_price")
                if payload.get("filled_avg_price") not in (None, "") else None),
            submitted_at=_parse_ts(payload.get("submitted_at")),
            external_replacement=externally_replaced,
            replaced_by=replaced_by,
            replaces=replaces,
            raw=payload,
            order_terms=_native_order_terms(payload,
                required=is_sentinel_key(payload.get('client_order_id'))))

    async def find_by_client_key(
            self, client_key: str) -> BrokerExactOrderLookup:
        request_started_at = self._now()
        identity_before = await self.identify_account()
        try:
            payload = await self._get(
                "/v2/orders:by_client_order_id",
                {"client_order_id": client_key})
            # Only the endpoint's explicit 404 establishes absence. A damaged
            # successful response must not cancel UNKNOWN while an accepted
            # order may still exist behind a lagging open-order view.
            if not isinstance(payload, dict) or not payload:
                raise MalformedBrokerPayload(
                    "successful exact order lookup must return an order object")
        except Exception as exc:  # noqa: BLE001
            if _is_not_found(exc):
                payload = None
            else:
                raise
        identity_after = await self.identify_account()
        return BrokerExactOrderLookup(
            client_key=client_key,
            request_started_at=request_started_at,
            request_completed_at=self._now(),
            identity_before=identity_before,
            identity_after=identity_after,
            order=self._to_order(payload) if payload else None)

    def _validate_submit_response(
            self, payload, *, client_key: str,
            instrument: BrokerInstrument, side: Side,
            quantity: Decimal | None, order_terms: OrderTerms = OrderTerms(),
            notional: Decimal | None = None) -> BrokerOrder:
        """A 2xx may acknowledge only the exact economics Sentinel sent."""
        if not isinstance(payload, dict):
            raise IncompleteBrokerPayload(
                "successful submit response must be an order object")
        required = (
            "id", "client_order_id", "symbol", "side", "status",
            "qty" if notional is None else "notional",
            "filled_qty", "type", "time_in_force", "order_class",
            "extended_hours")
        missing = [
            key for key in required
            if key not in payload
            or payload[key] is None
            or (key not in {"extended_hours", "order_class"} and payload[key] == "")]
        if missing:
            raise IncompleteBrokerPayload(
                "successful submit response omitted acknowledgement fields: "
                + ", ".join(missing))
        order = self._to_order(payload)
        if not order.broker_order_id:
            raise IncompleteBrokerPayload(
                "successful submit response omitted broker order id")
        if order.client_key != client_key:
            raise MalformedBrokerPayload(
                f"successful submit returned client_order_id "
                f"{order.client_key!r}, expected {client_key!r}")
        if order.side is not side:
            raise MalformedBrokerPayload(
                f"successful submit returned side {order.side.value}, "
                f"expected {side.value}")
        if order.quantity != quantity:
            raise MalformedBrokerPayload(
                f"successful submit returned quantity {order.quantity}, "
                f"expected {quantity}")
        if order.notional != notional:
            raise MalformedBrokerPayload("successful submit returned different notional")
        if order.instrument.security_id != instrument.security_id:
            raise MalformedBrokerPayload(
                "successful submit returned a different permanent security: "
                f"{order.instrument.security_id!r} != "
                f"{instrument.security_id!r}")
        if order.instrument.symbol != instrument.symbol:
            raise MalformedBrokerPayload(
                f"successful submit returned symbol {order.instrument.symbol!r}, "
                f"expected {instrument.symbol!r}")
        if (instrument.broker_id is not None
                and order.instrument.broker_id != instrument.broker_id):
            raise MalformedBrokerPayload(
                "successful submit returned stable asset id "
                f"{order.instrument.broker_id!r}, expected "
                f"{instrument.broker_id!r}")
        if order.order_terms != order_terms:
            raise MalformedOrderTerms('successful submit returned different order terms')
        if (side is Side.BUY and order_terms.limit_price is not None
                and order.filled_quantity > 0
                and order.filled_average_price > order_terms.limit_price):
            raise MalformedOrderTerms('successful submit reported a BUY fill above its limit')
        return order

    async def submit(self, *, client_key: str, instrument: BrokerInstrument,
                     side: Side, quantity: Decimal | None,
                     order_terms: OrderTerms = OrderTerms(),
                     notional: Decimal | None = None) -> CommandOutcome:
        return await self._submit_order(symbol=self._to_symbol(instrument.symbol),
            client_key=client_key, instrument=instrument, side=side,
            quantity=quantity, order_terms=order_terms, notional=notional)

    async def _submit_order(self, *, symbol: str, client_key: str,
                            instrument: BrokerInstrument, side: Side,
                            quantity: Decimal | None, order_terms: OrderTerms,
                            notional: Decimal | None = None) -> CommandOutcome:
        """Submit once using the adapter's already validated address."""
        from sentinel.trading_environment import TradingEnvironment
        require_order_transport_versions()
        body = _submit_body(symbol=symbol, client_key=client_key, side=side, quantity=quantity,
            order_terms=order_terms, capabilities=self.capabilities, notional=notional,
            fractional_limit=self.environment is TradingEnvironment.LIVE)
        async def attach_wire_check(request):
            async def before_headers(event, info):
                if (event in {"http11.send_request_headers.started", "http2.send_request_headers.started"}
                        and info["request"].method == b"POST"):
                    if self.environment is TradingEnvironment.LIVE:
                        from sentinel.execution.live_transport import recheck_live_before_headers
                        recheck_live_before_headers(self, client_key=client_key)
                    else:
                        from sentinel.execution.guarded import recheck_paper_before_headers
                        recheck_paper_before_headers(self, client_key=client_key)
            request.extensions["trace"] = before_headers

        try:
            async with self._httpx.AsyncClient(timeout=20.0, event_hooks={"request": [attach_wire_check]}) as client:
                try:
                    if self.environment is TradingEnvironment.PAPER and submission_group.sale_group() is not None:
                        from sentinel.execution.guarded import admit_planned_paper_sale
                        await admit_planned_paper_sale(self, asset_id=body["symbol"], client_key=client_key, side=side, instrument=instrument,
                                                      quantity=quantity, terms=order_terms, notional=notional)
                    self._require_transport_authority(
                        operation="SUBMIT", command_key=client_key, terms=order_terms,
                        instrument=instrument, side=side, quantity=quantity, notional=notional)
                    resp = await client.post(f"{self.base_url}/v2/orders", headers=self._headers(), json=body)
                    outcome = self._read_submit_response(resp, client_key=client_key, instrument=instrument,
                        side=side, quantity=quantity, order_terms=order_terms, notional=notional)
                except BaseException:
                    submission_group.stop(client_key)
                    raise
                if outcome.state is not S.ACKNOWLEDGED:
                    submission_group.stop(client_key)
                return outcome
        except (BrokerAuthorityRefused, MalformedBrokerPayload):
            raise
        except Exception as exc:  # noqa: BLE001
            submission_group.stop(client_key)
            return CommandOutcome(
                state=S.UNKNOWN, detail=f"{type(exc).__name__}: {exc}")

    def _read_submit_response(self, resp, *, client_key, instrument, side, quantity, order_terms, notional):
        if resp.status_code in (200, 201):
            try:
                payload = resp.json()
            except Exception as exc:  # noqa: BLE001
                return CommandOutcome(
                    state=S.UNKNOWN,
                    detail=f"2xx response body unreadable: {type(exc).__name__}: {exc}")
            try:
                order = self._validate_submit_response(
                    payload, client_key=client_key, instrument=instrument,
                    side=side, quantity=quantity, order_terms=order_terms, notional=notional)
            except (IncompleteBrokerPayload, MalformedOrderTerms) as exc:
                broker_order_id = (
                    str(payload.get("id") or "")
                    if isinstance(payload, dict) else "")
                return CommandOutcome(
                    state=S.UNKNOWN,
                    broker_order_id=broker_order_id or None,
                    detail=f"incomplete 2xx acknowledgement: {exc}")
            return _submit_outcome(order)
        return _submit_error_outcome(resp)

    async def cancel(self, broker_order_id: str) -> CommandOutcome:
        from urllib.parse import quote
        if (not isinstance(broker_order_id, str) or not broker_order_id
                or any(ord(char) < 33 or ord(char) == 127 for char in broker_order_id)):
            raise BrokerAuthorityRefused("cancel requires an exact broker order id")
        try:
            async with self._httpx.AsyncClient(timeout=20.0) as client:
                self._require_transport_authority(
                    operation="CANCEL", broker_order_id=broker_order_id)
                resp = await client.delete(
                    f"{self.base_url}/v2/orders/{quote(broker_order_id, safe='')}",
                    headers=self._headers())
        except BrokerAuthorityRefused:
            raise
        except Exception as exc:  # noqa: BLE001
            return CommandOutcome(
                state=S.UNKNOWN, detail=f"{type(exc).__name__}: {exc}")
        if resp.status_code in (200, 204):
            return CommandOutcome(
                state=S.ACKNOWLEDGED,
                broker_order_id=broker_order_id,
                detail="cancel accepted (unconfirmed)")
        if resp.status_code == 404:
            return CommandOutcome(state=S.REJECTED, detail="no such order")
        return CommandOutcome(
            state=S.UNKNOWN, detail=f"HTTP {resp.status_code}")

    async def recent_fills(self, since: datetime) -> Sequence[BrokerFill]:
        payload = await self._get(
            "/v2/account/activities/FILL", {"after": since.isoformat()})
        out = []
        for activity in payload or []:
            if not isinstance(activity, dict):
                continue
            out.append(BrokerFill(
                client_key=None,
                broker_order_id=str(activity.get("order_id") or ""),
                quantity=_required_dec(
                    activity.get("qty"),
                    where=f"activity {activity.get('id')} qty"),
                price=_required_dec(
                    activity.get("price"),
                    where=f"activity {activity.get('id')} price"),
                filled_at=_parse_ts(activity.get("transaction_time"))))
        return tuple(out)


def _fingerprint(orders) -> tuple:
    return tuple(contract.order_observation_fingerprint(order)
                 for order in sorted(orders, key=lambda item: item.broker_order_id))


def _position_fingerprint(positions) -> tuple:
    return tuple(sorted((
        position.instrument.security_id,
        position.instrument.symbol,
        position.instrument.broker_id or "",
        position.quantity,
    ) for position in positions))


def _merge_order_sets(opened, closed) -> tuple[list, bool]:
    merged = {order.broker_order_id: order for order in opened}
    stable = True
    for order in closed:
        if order.broker_order_id in merged:
            stable = False
        merged[order.broker_order_id] = order
    return list(merged.values()), stable


def _is_not_found(exc) -> bool:
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None) == 404


def _parse_ts(value) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _required_aware_ts(value, *, where: str) -> datetime:
    parsed = value if isinstance(value, datetime) else _parse_ts(value)
    if parsed is None or parsed.tzinfo is None:
        raise MalformedBrokerPayload(
            f"{where} must be a parseable timezone-aware timestamp")
    return parsed.astimezone(timezone.utc)


def _activity_settle_date(value) -> date:
    """Alpaca publishes an ISO calendar date, sometimes wrapped in UTC midnight."""
    if not isinstance(value, str):
        raise ValueError("missing settlement day")
    day = date.fromisoformat(value[:10])
    if value[:10] != day.isoformat() or value[10:] not in (
            "", "T00:00:00Z", "T00:00:00+00:00"):
        raise ValueError("invalid settlement day encoding")
    return day


_CONSIDERATION_LEGS = {
    ("MA", "CMA"): True, ("MA", "SCMA"): True, ("MA", "SMA"): False,
    ("REO", "REOC"): True, ("REO", "REOSC"): True, ("REO", "REOS"): False,
    ("DIV", "SDIV"): False,
}


def _consideration_cash_amount(event: dict, *, cash_allowed: bool) -> Decimal:
    """A group may describe its cash payout on every leg; only one posts cash."""
    where = f"Activity SSE {event.get('event_id')} consideration"
    quantity = _required_dec(event.get("qty"), where=f"{where} qty", allow_negative=True)
    amount = _required_dec(event.get("net_amount"), where=f"{where} net_amount",
                           allow_negative=True)
    if quantity != 0:
        if amount != 0:
            raise MalformedBrokerPayload(f"{where} share leg has nonzero net_amount")
        return amount
    if not cash_allowed:
        raise MalformedBrokerPayload(f"{where} stock-only action has no share quantity")
    payout = _required_dec(event["details"].get("cash_payout"), where=f"{where} cash_payout")
    if amount != payout:
        raise MalformedBrokerPayload(f"{where} cash_payout differs from net_amount")
    return amount


_ACTIVITY_BUSINESS_TIME_FLOOR = datetime(1970, 1, 1, tzinfo=timezone.utc)
ACTIVITY_FILL_INTERVAL_SOURCE = "alpaca_trading_activity_sse_candidate"
ACTIVITY_FILL_INTERVAL_SEMANTICS = (
    "ALPACA_ACCOUNT_ACTIVITY_BOUNDED_SNAPSHOT_UNACCEPTED_V2"
)
_OBSERVATION_PREFIX = "broker-observation:v4:"
_WITNESS_PREFIX = "terminal-recovery-witness:v3:"
_PROVENANCE_PREFIX = _OBSERVATION_PREFIX
_DB_INCARCERATION_CURSOR = "broker-recovery-db-incarnation:v1"
_DB_CURSOR = _DB_INCARCERATION_CURSOR

class ActivityCorrectionRequiresRecovery(RuntimeError):
    """A correction/bust needs reversal semantics before trading may continue."""

    def __init__(self, message, *, raw_event=None, account_identity=None):
        super().__init__(message)
        self.raw_event = dict(raw_event) if raw_event is not None else None
        self.account_identity = account_identity

class RestoreGradeIncreaseDeferred(RuntimeError):
    """A database takeover has not yet made predecessor DAY orders harmless."""

def _loads_state(raw, *, where: str) -> dict:
    if isinstance(raw, dict):
        value = raw
    else:
        try:
            value = json.loads(str(raw))
        except Exception as exc:
            raise RuntimeError(f"{where} is not valid JSON") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"{where} must be a JSON object")
    return value

def _json(raw, *, where: str) -> dict:
    if isinstance(raw, dict):
        value = raw
    else:
        try:
            value = json.loads(str(raw))
        except Exception as exc:
            raise RuntimeError(f"{where} is not valid JSON") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"{where} must be a JSON object")
    return value

@dataclass(frozen=True)
class AccountBoundObservation(contract.BrokerObservation):
    """Observation carrying the account identity that bracketed its reads."""

    account_identity: Optional[contract.BrokerAccountIdentity] = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.account_identity is not None:
            if (not self.account_identity.broker
                    or not self.account_identity.account_id):
                raise ValueError("account-bound observation identity is incomplete")

@dataclass(frozen=True)
class NativeBrokerFill(contract.BrokerFill):
    """Fill whose broker-native activity id is the idempotency authority."""

    activity_id: Optional[str] = None
    asset_id: Optional[str] = None
    side: Optional[Side] = None
    raw: dict = field(default_factory=dict)
    cash_amount: Optional[Decimal] = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.activity_id is not None and not str(self.activity_id).strip():
            raise ValueError("native fill activity id must be non-empty")
        if self.cash_amount is not None and (
                not isinstance(self.cash_amount, Decimal) or not self.cash_amount.is_finite()):
            raise ValueError("native fill cash impact must be a finite Decimal")

OriginalAlpaca = AlpacaExecutionBroker

class HardenedAlpacaExecutionBroker(OriginalAlpaca):
    """Alpaca adapter with account, asset and activity evidence tightened."""

    def _validate_submit_response(
            self, payload, *, client_key: str,
            instrument: contract.BrokerInstrument,
            side: contract.Side, quantity: Decimal | None,
            order_terms: OrderTerms = OrderTerms(), notional: Decimal | None = None):
        # Alpaca represents a simple order as either "" or "simple".  PR
        # #184's validator accepted only the latter, turning a valid 2xx into
        # false uncertainty.  Normalize only this documented equivalence;
        # bracket/oco/oto values still fail closed in the original validator.
        if isinstance(payload, dict) and payload.get("order_class") == "":
            payload = dict(payload)
            payload["order_class"] = "simple"
        return OriginalAlpaca._validate_submit_response(
            self, payload, client_key=client_key, instrument=instrument,
            side=side, quantity=quantity, order_terms=order_terms, notional=notional)

    async def account_cash_activities(
            self, *, after: datetime,
            through: datetime) -> BrokerCashActivityBatch:
        floor = _required_aware_ts(
            after, where="cash activity lower boundary")
        upper = _required_aware_ts(
            through, where="cash activity upper boundary")
        if floor > upper:
            raise MalformedBrokerPayload(
                "cash activity lower boundary is later than upper boundary")

        activities: list[BrokerCashActivity] = []
        seen_ids: set[str] = set()
        page_token: Optional[str] = None
        last_recognized_id: Optional[str] = None
        for _page in range(MAX_ACTIVITY_PAGES):
            # Category, not a fixed activity-type allowlist.  A vendor-added
            # non-zero cash type must reach Sentinel and become a refusal;
            # filtering it at the request would make the negative space
            # unknowable and could defeat cash authority.
            params = {
                "category": "non_trade_activity",
                "after": floor.isoformat(),
                "until": upper.isoformat(),
                "direction": "asc",
                "page_size": ACTIVITY_PAGE_SIZE,
            }
            if page_token:
                params["page_token"] = page_token
            page = await self._get("/v2/account/activities", params)
            if not isinstance(page, list):
                raise MalformedBrokerPayload(
                    "account-activities response must be an array")
            if len(page) > ACTIVITY_PAGE_SIZE:
                raise MalformedBrokerPayload(
                    "account-activities page exceeds requested page size")
            if not page:
                return BrokerCashActivityBatch(
                    activities=tuple(activities), processed_through=upper,
                    completeness=contract.Completeness.COMPLETE,
                    last_activity_id=last_recognized_id)

            page_ids: list[str] = []
            for item in page:
                if not isinstance(item, dict):
                    raise MalformedBrokerPayload(
                        "account-activities page contains a non-object row")
                activity_id = str(item.get("id") or "").strip()
                if not activity_id:
                    raise MalformedBrokerPayload(
                        "account activity row has no native activity id")
                if activity_id in seen_ids:
                    raise MalformedBrokerPayload(
                        "account-activities pagination repeated native id "
                        f"{activity_id}")
                seen_ids.add(activity_id)
                page_ids.append(activity_id)
                activity_type = str(
                    item.get("activity_type") or "").upper()
                amount = _required_dec(
                    item.get("net_amount"),
                    where=f"account activity {activity_id} net_amount",
                    allow_negative=True)
                if activity_type not in RECOGNIZED_ACTIVITY_TYPES:
                    if amount == 0:
                        # A non-cash corporate event is outside this cash
                        # ledger. Its native id still participates in page
                        # progress, but it does not pretend to be cash.
                        continue
                    raise MalformedBrokerPayload(
                        "unrecognized non-trade cash activity "
                        f"{activity_id}: type={activity_type!r}, "
                        f"net_amount={amount}")
                try:
                    activity_date = date.fromisoformat(
                        str(item.get("date") or "")[:10])
                except ValueError:
                    raise MalformedBrokerPayload(
                        f"account activity {activity_id} has invalid date "
                        f"{item.get('date')!r}") from None
                activities.append(BrokerCashActivity(
                    activity_id=activity_id,
                    activity_type=activity_type,
                    activity_date=activity_date,
                    net_amount=amount,
                    raw=item,
                ))
                last_recognized_id = activity_id

            if len(page) < ACTIVITY_PAGE_SIZE:
                return BrokerCashActivityBatch(
                    activities=tuple(activities), processed_through=upper,
                    completeness=contract.Completeness.COMPLETE,
                    last_activity_id=last_recognized_id)
            next_token = page_ids[-1]
            if not next_token or next_token == page_token:
                return BrokerCashActivityBatch(
                    activities=tuple(activities), processed_through=upper,
                    completeness=contract.Completeness.TRUNCATED,
                    last_activity_id=last_recognized_id)
            page_token = next_token

        return BrokerCashActivityBatch(
            activities=tuple(activities), processed_through=upper,
            completeness=contract.Completeness.TRUNCATED,
            last_activity_id=last_recognized_id)

    async def _rest_recent_fills(
            self, since: datetime,
            through: Optional[datetime]) -> Sequence[contract.BrokerFill]:
        floor = _required_aware_ts(
            since, where="fill activity lower boundary")
        upper = (_required_aware_ts(
            through, where="fill activity upper boundary")
                 if through is not None else None)
        if upper is not None and floor > upper:
            raise MalformedBrokerPayload(
                "fill activity lower boundary is later than upper boundary")
        out: list[contract.BrokerFill] = []
        seen_ids: set[str] = set()
        page_token: Optional[str] = None
        for _page in range(MAX_ACTIVITY_PAGES):
            params = {
                "after": floor.isoformat(),
                "direction": "asc",
                "page_size": ACTIVITY_PAGE_SIZE,
            }
            if upper is not None:
                params["until"] = upper.isoformat()
            if page_token:
                params["page_token"] = page_token
            page = await self._get("/v2/account/activities/FILL", params)
            if not isinstance(page, list):
                raise MalformedBrokerPayload(
                    "fill activities response must be an array")
            if len(page) > ACTIVITY_PAGE_SIZE:
                raise MalformedBrokerPayload(
                    "fill activities page exceeds requested page size")
            if not page:
                return tuple(out)
            page_ids: list[str] = []
            for item in page:
                if not isinstance(item, dict):
                    raise MalformedBrokerPayload(
                        "fill activities page contains a non-object row")
                activity_id = str(item.get("id") or "").strip()
                if not activity_id:
                    raise MalformedBrokerPayload(
                        "fill activity has no broker-native id")
                if activity_id in seen_ids:
                    raise MalformedBrokerPayload(
                        "fill activity pagination repeated native id "
                        f"{activity_id}")
                seen_ids.add(activity_id)
                page_ids.append(activity_id)
                broker_order_id = str(item.get("order_id") or "").strip()
                if not broker_order_id:
                    raise MalformedBrokerPayload(
                        f"fill activity {activity_id} omitted order_id")
                out.append(NativeBrokerFill(
                    activity_id=activity_id,
                    client_key=None,
                    broker_order_id=broker_order_id,
                    quantity=_required_dec(
                        item.get("qty"),
                        where=f"activity {activity_id} qty"),
                    price=_required_dec(
                        item.get("price"),
                        where=f"activity {activity_id} price"),
                    filled_at=_required_aware_ts(
                        item.get("transaction_time"),
                        where=f"activity {activity_id} transaction_time"),
                ))
            if len(page) < ACTIVITY_PAGE_SIZE:
                return tuple(out)
            next_token = page_ids[-1]
            if not next_token or next_token == page_token:
                raise MalformedBrokerPayload(
                    "fill activity pagination cannot prove completeness")
            page_token = next_token
        raise MalformedBrokerPayload(
            "fill activity traversal hit its page cap; refusing to imply "
            "complete recovery history")

    async def recent_fills(
            self, since: datetime) -> Sequence[contract.BrokerFill]:
        return await self._rest_recent_fills(since, None)

    # Historical recovery callers retain their existing entry point.
    _recent_fills_bounded = _rest_recent_fills

    async def _observe_snapshot(
            self, *, terminal_floor: Optional[datetime] = None,
            recovery_through: Optional[datetime] = None):
        # The base adapter already binds ordinary snapshots with identity
        # reads around every major phase.  This overlay needs an additional
        # outer fence only when it adds fill-activity recovery work.
        if terminal_floor is None:
            return await OriginalAlpaca._observe_snapshot(
                self, terminal_floor=terminal_floor,
                recovery_through=recovery_through)
        account_before = await self.identify_account()
        observed = await OriginalAlpaca._observe_snapshot(
            self, terminal_floor=terminal_floor,
            recovery_through=recovery_through)

        if not self.capabilities.recent_fill_history:
            return replace(observed, completeness=contract.Completeness.PARTIAL,
                           terminal_recovery_through=None)

        # A fill activity is keyed to when the economic event occurred, not
        # to the order's ancient submitted_at.  Join a newly reported fill
        # back to its exact order so a CANCELLED/FILLED command cannot age
        # out of closed-order pagination and then mutate silently (#127).
        orders = list(observed.orders)
        fills: Sequence[contract.BrokerFill] = ()
        known_order_ids = {o.broker_order_id for o in orders}
        if terminal_floor is not None:
            fills = await self._recent_fills_bounded(
                terminal_floor, recovery_through)
            for fill in fills:
                if fill.broker_order_id in known_order_ids:
                    continue
                payload = await self._get(
                    f"/v2/orders/{quote(fill.broker_order_id, safe='')}")
                if not isinstance(payload, dict):
                    raise MalformedBrokerPayload(
                        "late-fill exact order lookup returned no order object")
                order = self._to_order(payload)
                if order.broker_order_id != fill.broker_order_id:
                    raise MalformedBrokerPayload(
                        "late-fill exact order lookup changed broker order id")
                orders.append(order)
                known_order_ids.add(order.broker_order_id)

        account_after = await self.identify_account()
        completeness = observed.completeness
        if (account_after.broker != account_before.broker
                or account_after.account_id != account_before.account_id):
            completeness = contract.Completeness.INCONSISTENT

        return AccountBoundObservation(
            observed_at=observed.observed_at,
            started_at=observed.started_at,
            orders=tuple(orders),
            positions=tuple(observed.positions),
            completeness=completeness,
            terminal_recovery_through=observed.terminal_recovery_through,
            account_identity=account_before,
            fills=tuple(fills),
            fill_history_complete=True,
        )

CurrentAlpaca = HardenedAlpacaExecutionBroker

class FinancialGradeAlpacaExecutionBroker(OriginalAlpaca):
    """Alpaca adapter using stable asset identity and unified Activity SSE."""

    # The generic flag historically implied more than Alpaca can prove from
    # open-order REST enumeration after a stale restore. Ordinary pagination
    # remains usable, but restore-grade safety is supplied by the independent
    # DB-incarnation/DAY-order fence below, not by this claim.
    capabilities = replace(
        OriginalAlpaca.capabilities,
        complete_order_pagination=False,
        recent_fill_history=False,
    )
    restore_grade_order_recovery = False
    account_snapshot_freshness = False
    # Candidate parser only. Alpaca's current changelog lists Activity SSE
    # for the Trading API, but method presence and documentation cannot
    # prove that this paper account's APCA credentials can reach the stream.
    # Keep every authority claim false until a real reachable account-bound
    # NAS integration passes acceptance; production guards cannot call it.
    financial_activity_sse = False
    candidate_financial_activity_sse = True
    candidate_account_fill_interval_evidence = True
    account_fill_interval_nas_accepted = False

    # Select the account-bound read/validation behavior explicitly. Historical
    # ticker adapters remain uncertified; production has no hardening MRO chain.
    _validate_submit_response = HardenedAlpacaExecutionBroker._validate_submit_response
    _observe_snapshot = HardenedAlpacaExecutionBroker._observe_snapshot
    _rest_recent_fills = HardenedAlpacaExecutionBroker._rest_recent_fills

    async def submit(
            self, *, client_key: str,
            instrument: contract.BrokerInstrument,
            side: contract.Side,
            quantity: Decimal | None,
            order_terms: OrderTerms = OrderTerms(), notional: Decimal | None = None) -> contract.CommandOutcome:
        if not instrument.broker_id:
            raise BrokerAuthorityRefused(
                "Alpaca submit requires the durable broker asset_id; "
                "ticker-only mutation is not certified")
        # Alpaca's create-order `symbol` parameter accepts an asset ID. Use
        # that stable handle directly so a symbol remap cannot retarget the
        # mutation between the final identity read and POST.
        return await self._submit_order(symbol=str(instrument.broker_id),
            client_key=client_key, instrument=instrument, side=side,
            quantity=quantity, order_terms=order_terms, notional=notional)

    async def _bounded_activity_events(
            self, *, after: datetime,
            through: datetime,
            since_event_id: Optional[str] = None,
            verify_snapshot_replay: bool = False,
            require_account_history: bool = False,
            cash_activity: bool = False,
            trade_amendments: Optional[list] = None,
            cash_revision_candidates: Optional[list[dict]] = None,
            native_account: Optional[list[tuple[str, str, str]]] = None,
            expected_identity: Optional[contract.BrokerAccountIdentity] = None,
            expected_account_uuid: Optional[str] = None,
            ) -> tuple[dict, ...]:
        floor = _required_aware_ts(
            after, where="Activity SSE lower boundary")
        upper = _required_aware_ts(
            through, where="Activity SSE upper boundary")
        if floor > upper:
            raise MalformedBrokerPayload(
                "Activity SSE lower boundary exceeds upper boundary")
        account = await self.identify_account()
        account_uuid = str(account.raw.get("id") or "").strip()
        if not account_uuid:
            raise MalformedBrokerPayload(
                "Alpaca account payload has no UUID for Activity SSE binding")
        live_stream = self.broker_namespace == "alpaca-live"
        if live_stream:
            admitted = self._require_transport_authority(operation="ACTIVITY_READ")
            if admitted.subject.account_id != account_uuid:
                raise MalformedBrokerPayload("Activity SSE account differs from the signed LIVE account")
        if expected_account_uuid is not None and account_uuid != expected_account_uuid:
            raise MalformedBrokerPayload("Activity SSE amendment predecessor read changed account")
        if expected_identity is not None and (
                (account.broker, account.account_id, account_uuid) != (
                    expected_identity.broker, expected_identity.account_id,
                    expected_identity.raw.get("id"))):
            raise MalformedBrokerPayload("Activity SSE account differs from the order observation")
        if require_account_history:
            created_at = _required_aware_ts(
                account.raw.get("created_at"),
                where="Activity SSE account creation time")
            if not datetime(2026, 2, 12, tzinfo=timezone.utc) <= created_at <= upper:
                raise MalformedBrokerPayload(
                    "Activity SSE account predates complete source history "
                    "or has a future creation time")
        headers = dict(self._headers())
        headers["Accept"] = "text/event-stream"

        cursor = None if since_event_id is None else str(since_event_id).strip()
        if cursor == "":
            raise MalformedBrokerPayload("Activity SSE since_event_id must be non-empty")

        @asynccontextmanager
        async def response(params):
            from httpx import TransportError
            try:
                async with self._read_client(60.0) as client:
                    self._require_transport_authority(operation="ACTIVITY_READ")
                    async with client.stream(
                            "GET", f"{self.base_url}/v2beta1/events/activities",
                            headers=headers, params=dict(params), timeout=60.0) as resp:
                        if resp.status_code in (401, 403):
                            raise AlpacaCredentialsRefused(
                                f"Activity SSE authority refused with HTTP {resp.status_code}")
                        if resp.status_code != 200:
                            raise RuntimeError(f"Activity SSE returned HTTP {resp.status_code}")
                        yield resp
            except (OSError, TransportError) as exc:
                raise RuntimeError(f"Activity SSE transport failed: {type(exc).__name__}: {exc}") from exc

        def validate(event, *, prior_event, references):
            event_id = str(event.get("event_id") or "").strip()
            ref_id = str(event.get("ref_id") or "").strip()
            event_account = str(event.get("account_id") or "").strip()
            native_event = (event if ref_id and
                str(event.get("activity_type") or "").upper() == "TRD" else None)
            if not event_id or not ref_id:
                raise MalformedBrokerPayload(
                    "Activity SSE event omitted event_id/ref_id",
                    raw_event=native_event)
            if "account_id" in event and event_account != account_uuid:
                raise MalformedBrokerPayload(
                    "Activity SSE event belongs to another account",
                    raw_event=native_event)
            # The cash and fill consumers below are USD ledgers and
            # accept only completed economic state changes.  Alpaca's
            # common envelope requires both fields; silently accepting
            # a missing/foreign currency would interpret local-currency
            # ``net_amount``/``price`` values as USD, while accepting a
            # non-final status could book economics before completion.
            currency = str(event.get("currency") or "").strip().upper()
            if currency != "USD":
                raise MalformedBrokerPayload(
                    f"Activity SSE event {event_id} currency "
                    f"{currency or '<missing>'!r} is not USD",
                    raw_event=native_event)
            status = str(event.get("status") or "").strip().lower()
            if status != "executed":
                raise MalformedBrokerPayload(
                    f"Activity SSE event {event_id} status "
                    f"{status or '<missing>'!r} is not executed",
                    raw_event=native_event)
            try:
                business_at = _required_aware_ts(
                    event.get("at"),
                    where=f"Activity SSE {event_id} business time")
            except MalformedBrokerPayload as exc:
                raise MalformedBrokerPayload(
                    str(exc), raw_event=native_event) from exc
            if not (floor <= business_at <= upper):
                raise MalformedBrokerPayload(
                    f"Activity SSE event {event_id} business time lies "
                    "outside the requested bounded snapshot",
                    raw_event=native_event)
            try:
                _required_aware_ts(
                    event.get("executed_at"),
                    where=f"Activity SSE {event_id} execution time")
            except MalformedBrokerPayload as exc:
                raise MalformedBrokerPayload(str(exc), raw_event=event) from exc
            try:
                _activity_settle_date(event.get("settle_date"))
            except ValueError as exc:
                raise MalformedBrokerPayload(
                    f"Activity SSE event {event_id} settle_date is "
                    "not an ISO settlement day", raw_event=native_event) from exc
            if event_id == prior_event:
                raise MalformedBrokerPayload(
                    f"Activity SSE repeated event_id {event_id}",
                    raw_event=native_event)
            if not references.add(ref_id):
                raise MalformedBrokerPayload(
                    f"Activity SSE repeated ref_id {ref_id}",
                    raw_event=native_event)
            if prior_event and event_id <= prior_event:
                raise MalformedBrokerPayload(
                    "Activity SSE event_id order is not strictly monotonic",
                    raw_event=native_event)
            if not isinstance(event.get("details"), dict):
                raise MalformedBrokerPayload(
                    f"Activity SSE event {event_id} has no details object",
                    raw_event=native_event)
            return event_id

        async def request(params, *, retain):
            digest = hashlib.sha256()
            retained = []
            last = ""
            anchor = None
            with activity_stream.UniqueReferences() as references:
                async with response(params) as resp:
                    async for event in activity_stream.events(
                            resp.aiter_lines(), malformed=MalformedBrokerPayload):
                        last = validate(event, prior_event=last, references=references)
                        if "since_id" in params and last < cursor:
                            raise MalformedBrokerPayload("Activity SSE cursor replay crossed behind its durable id")
                        if cursor is None or last >= cursor:
                            encoded = json.dumps(event, sort_keys=True, separators=(",", ":")).encode()
                            if last == cursor:
                                anchor = hashlib.sha256(encoded).digest()
                            else:
                                digest.update(encoded + b"\\n")
                            if retain:
                                retained.append(event)
            # Trading API activities are scoped by the owned endpoint and may
            # omit the partner stream's per-event account_id. Bind every finite
            # response to the same native account on both sides of the read.
            account_after = await self.identify_account()
            if ((account_after.broker, account_after.account_id)
                    != (account.broker, account.account_id)
                    or str(account_after.raw.get("id") or "").strip() != account_uuid
                    or (self.financial_activity_sse
                        and account_after.raw.get("created_at") != account.raw.get("created_at"))):
                raise MalformedBrokerPayload(
                    "Alpaca account identity changed around Activity SSE read")
            if live_stream:
                self._require_transport_authority(operation="ACTIVITY_READ")
            if native_account is not None and not native_account:
                native_account.append((account.broker, account.account_id, account_uuid))
            return last, anchor, digest.digest(), tuple(retained)

        def accepted(events):
            if cash_activity:
                for event in events:
                    kind = str(event["details"].get("execution_type") or "").strip().lower()
                    if str(event.get("previous_id") or "").strip() or kind in {"trade_correct", "trade_bust"}:
                        parse_failure = None
                        if (trade_amendments is not None and self.financial_activity_sse
                                and event.get("activity_type") == "TRD"
                                and kind in {"trade_correct", "trade_bust"}):
                            from sentinel.execution.alpaca_trade_amendments import parse
                            try:
                                trade_amendments.append(parse(event, account_uuid=account_uuid))
                            except MalformedBrokerPayload as exc:
                                parse_failure = exc
                            else:
                                continue
                        if cash_revision_candidates is not None and self.financial_activity_sse:
                            from sentinel.execution.alpaca_cash_amendments import is_revision_candidate
                            if is_revision_candidate(event, version=2 if self.broker_namespace == "alpaca" else 1):
                                cash_revision_candidates.append(event)
                                continue
                        identity = contract.BrokerAccountIdentity(account.broker, account.account_id, {"id": account_uuid})
                        raise ActivityCorrectionRequiresRecovery(
                            "Activity SSE reported a correction/bust; cash/fill "
                            "authority is fenced until the prior ref_id is reversed",
                            raw_event=event, account_identity=identity) from parse_failure
            return events

        # Timestamp filters establish only a *bounded snapshot*. They are
        # not a replay cursor because Alpaca filters business time (`at`),
        # while delayed/backfilled events append later in event_id order.
        bounds = {"since": floor.isoformat(), "until": upper.isoformat()}
        head, anchor, discovery_digest, snapshot = await request(bounds, retain=cursor is None)
        if cursor is None:
            if verify_snapshot_replay:
                replay_head, _, replay_digest, _ = await request(bounds, retain=False)
                if (replay_head, replay_digest) != (head, discovery_digest):
                    raise MalformedBrokerPayload(
                        "Activity SSE bounded snapshot replay disagreed with its discovery snapshot")
            return accepted(snapshot)
        if head and head < cursor:
            raise MalformedBrokerPayload("Activity SSE bounded upper event_id regressed")
        if anchor is None:
            raise MalformedBrokerPayload("Activity SSE exhaustive discovery omitted the retained event cursor")
        if head == cursor:
            return ()
        replay_head, replay_anchor, replay_digest, replay = await request(
            {"since_id": cursor, "until_id": head}, retain=True)
        if not replay or replay_head != head:
            raise MalformedBrokerPayload("Activity SSE cursor replay did not reach its bounded upper id")
        if replay_digest != discovery_digest or (replay_anchor is not None and replay_anchor != anchor):
            raise MalformedBrokerPayload("Activity SSE cursor replay disagreed with its discovery snapshot")
        return accepted(replay)

    async def _replay_cash_revision_predecessors(self, *, candidates, events, since_event_id,
                                                 through, account):
        from sentinel.execution import alpaca_cash_amendments as cash_amendments

        history = (events if since_event_id is None else
                   await self._bounded_activity_events(
                       after=_ACTIVITY_BUSINESS_TIME_FLOOR, through=through,
                       verify_snapshot_replay=True, require_account_history=True,
                       expected_identity=account))
        by_ref = {event["ref_id"]: event for event in history}
        revisions = []
        for event in candidates:
            try:
                if by_ref.get(event["ref_id"]) != event or event["previous_id"] not in by_ref:
                    raise cash_amendments.CashRevisionRefused("bounded replay lacks the exact native cash predecessor")
                revisions.append(cash_amendments.decode(
                    by_ref[event["previous_id"]], event, native_account_uuid=account.raw["id"],
                    version=2 if self.broker_namespace == "alpaca" else 1))
            except cash_amendments.CashRevisionRefused as exc:
                raise ActivityCorrectionRequiresRecovery(
                    f"Activity SSE cash correction/bust requires native recovery: {exc}",
                    raw_event=event, account_identity=account) from exc
        return tuple(revisions)

    async def account_cash_activities(
            self, *, after: datetime,
            through: datetime,
            since_event_id: Optional[str] = None
            ) -> broker_cash.BrokerCashActivityBatch:
        requested_floor = _required_aware_ts(
            after, where="cash activity lower boundary")
        upper = _required_aware_ts(
            through, where="cash activity upper boundary")
        if requested_floor > upper:
            raise MalformedBrokerPayload(
                "cash activity lower boundary exceeds upper boundary")
        amendments = []
        native_account = []
        cash_revision_candidates = []
        events = await self._bounded_activity_events(
            # Never use the caller's business-time baseline for discovery.
            # Publication-order replay begins only after this exhaustive
            # snapshot has captured the current upper event_id.
            after=_ACTIVITY_BUSINESS_TIME_FLOOR, through=through,
            since_event_id=since_event_id,
            verify_snapshot_replay=self.financial_activity_sse,
            require_account_history=self.financial_activity_sse,
            cash_activity=True, trade_amendments=amendments, native_account=native_account,
            cash_revision_candidates=cash_revision_candidates)
        revisions = ()
        revised_refs = set()
        if cash_revision_candidates:
            broker_name, account_id, account_uuid = native_account[0]
            subject = contract.BrokerAccountIdentity(broker_name, account_id, {"id": account_uuid})
            revisions = await self._replay_cash_revision_predecessors(
                candidates=cash_revision_candidates, events=events, since_event_id=since_event_id,
                through=through, account=subject)
            revised_refs = {revision.after.reference for revision in revisions}
        activities: list[broker_cash.BrokerCashActivity] = []
        last_ref: Optional[str] = None
        omitted_fees: list[dict] = []
        security_transfers: list[dict] = []
        for event in events:
            if event["ref_id"] in revised_refs:
                continue
            activity_type = str(event.get("activity_type") or "").upper()
            activity_subtype = str(
                event.get("activity_subtype") or "").upper()
            if activity_type == "TRD":
                # An owned fill supplies trade cash through the fill journal.
                # This cursor owns only the separate non-trade cash ledger.
                # Trade amendments have a separate typed batch member.
                continue
            if activity_type in {"ACATS", "FOPT", "JNLS"}:
                from sentinel.execution.alpaca_security_transfers import (
                    SecurityTransferRefused, validate_event)
                try:
                    if not self.financial_activity_sse or not native_account:
                        raise SecurityTransferRefused("stream is unqualified")
                    validate_event(event, native_account=native_account[0][2])
                except SecurityTransferRefused as exc:
                    raise broker_cash.BrokerCashAuthorityRefused(
                        f"Activity SSE securities transfer ({activity_type}) lacks native proof") from exc
                security_transfers.append(event)
                continue
            if activity_type not in broker_cash.RECOGNIZED_ACTIVITY_TYPES:
                # Missing net_amount is not evidence that a newly added
                # vendor activity type has no economic effect. Refuse the
                # unknown taxonomy before any field-based filtering.
                raise MalformedBrokerPayload(
                    "unrecognized Activity SSE cash/economic type "
                    f"{activity_type!r}")
            leg_type = (activity_type, activity_subtype)
            if event.get("net_amount") is None:
                from sentinel.execution.alpaca_custody import candidate as custody_candidate
                cash_amount_required = (
                    leg_type in _CONSIDERATION_LEGS
                    or (self.financial_activity_sse and self.broker_namespace == "alpaca" and custody_candidate(event))
                    or activity_type in (
                        broker_cash.EXTERNAL_ACTIVITY_TYPES
                        | frozenset({
                            "FEE", "CFEE", "INT", "INTNRA", "INTTW",
                            "WH", "CGD", "CIL", "PTC", "PTR", "FIMAT",
                            "OPASN", "OPEXC", "OPTRD", "OPCSH",
                        }))
                    or (activity_type.startswith("DIV")
                        and activity_subtype != "SDIV")
                    or (activity_type == "OPCA"
                        and (activity_subtype.endswith("CMA")
                             or activity_subtype == "DIV.CDIV")))
                if cash_amount_required:
                    if self.financial_activity_sse and self.broker_namespace == "alpaca":
                        if activity_type == "FEE" and "net_amount" not in event:
                            omitted_fees.append(event)
                            continue
                        from sentinel.execution.evidence import BrokerEvidencePending
                        raise BrokerEvidencePending("CASH_AMOUNT_PENDING", reference=event["ref_id"])
                    raise MalformedBrokerPayload(
                        "Activity SSE cash event "
                        f"{event.get('event_id')} ({activity_type}) "
                        "omitted net_amount")
                continue
            elif leg_type in _CONSIDERATION_LEGS:
                amount = _consideration_cash_amount(
                    event, cash_allowed=_CONSIDERATION_LEGS[leg_type])
            else:
                amount = _required_dec(
                    event["net_amount"],
                    where=f"Activity SSE {event.get('event_id')} net_amount",
                    allow_negative=True)
            # The common-envelope validator above has already established
            # that this is the broker's required exact settlement date.
            # Execution time is not a substitute: changing which session
            # owns an external flow changes time-weighted performance.
            activity_date = _activity_settle_date(event["settle_date"])
            ref_id = str(event["ref_id"])
            activities.append(broker_cash.BrokerCashActivity(
                activity_id=ref_id,
                activity_type=activity_type,
                activity_date=activity_date,
                net_amount=amount,
                raw=event,
            ))
            last_ref = ref_id
        trade_history = trade_publications = ()
        if amendments:
            # A delayed revision can reference an execution older than the cash
            # cursor or absent from a cumulative-only command's cache.
            history = (events if since_event_id is None else
                       await self._bounded_activity_events(
                           after=_ACTIVITY_BUSINESS_TIME_FLOOR, through=through,
                           require_account_history=True, verify_snapshot_replay=True,
                           expected_account_uuid=amendments[0].account_uuid))
            revised_orders = {event.broker_order_id for event in amendments}
            event_head = events[-1]["event_id"]
            trade_history = tuple(event for event in history
                                  if event["event_id"] <= event_head
                                  and event.get("activity_type") == "TRD"
                                  and event["details"].get("order_id") in revised_orders)
            trade_publications = tuple(event for event in events
                                       if event.get("activity_type") == "TRD"
                                       and event["details"].get("order_id") in revised_orders)
            retained_history = {event["event_id"]: event for event in trade_history}
            for event in trade_publications:
                if retained_history.get(event["event_id"]) != event:
                    raise MalformedBrokerPayload(
                        "Alpaca trade history disagrees with the bounded publication", raw_event=event)
        batch = broker_cash.BrokerCashActivityBatch(
            activities=tuple(activities),
            processed_through=upper,
            completeness=contract.Completeness.COMPLETE,
            last_activity_id=last_ref,
            last_event_id=(str(events[-1]["event_id"])
                           if events else since_event_id),
            trade_amendments=tuple(amendments),
            trade_history=trade_history,
            trade_publications=trade_publications,
            native_account=native_account[0] if native_account else None,
            cash_revisions=revisions,
            security_transfers=tuple(security_transfers),
        )
        from sentinel.execution import trade_activity_window
        trade_activity_window.observe(batch=batch, after=since_event_id, events=events, decode=self._activity_execution_fill)
        if omitted_fees:
            from sentinel.execution.evidence import OmittedFeeAmountPending
            raise OmittedFeeAmountPending(batch=batch, events=tuple(omitted_fees),
                                         trades=tuple(event for event in events if event.get("activity_type") == "TRD"))
        return batch

    async def account_fill_interval_evidence(
            self, *, session: date,
            interval_start: datetime
            ) -> contract.BrokerFillIntervalEvidence:
        """Return a repeated bounded-snapshot account-wide acceptance candidate.

        ``Completeness.COMPLETE`` describes the terminated, exhaustively
        replayed snapshot through the queried business-time boundary. It is
        not a fixed publication frontier, cash or late-publication finality:
        the deliberately non-certified semantics
        and false capability bit prevent trial persistence until the paper
        endpoint and its correction/finality behavior pass NAS acceptance.
        """
        if type(session) is not date:
            raise MalformedBrokerPayload(
                "fill interval requested session must be a date")
        requested_floor = _required_aware_ts(
            interval_start, where="fill interval lower boundary")
        from sentinel.feed import calendar  # noqa: PLC0415

        _opened, official_close = calendar.session_window(session)
        close_utc = official_close.astimezone(timezone.utc)
        if requested_floor > close_utc:
            raise MalformedBrokerPayload(
                "fill interval begins after the requested official XNYS "
                "close")

        request_started_at = self._now()
        processed_through = request_started_at
        if processed_through < close_utc:
            raise MalformedBrokerPayload(
                "fill interval cannot be observed before the requested "
                "official XNYS close")

        identity_before = await self.identify_account()
        native_before = str(
            identity_before.raw.get("id") or "").strip()
        if not native_before:
            raise MalformedBrokerPayload(
                "Alpaca account payload has no UUID for fill-interval "
                "identity bracketing")
        events = await self._bounded_activity_events(
            after=_ACTIVITY_BUSINESS_TIME_FLOOR,
            through=processed_through,
            verify_snapshot_replay=True)
        identity_after = await self.identify_account()
        native_after = str(identity_after.raw.get("id") or "").strip()
        request_completed_at = self._now()
        if request_completed_at < request_started_at:
            raise MalformedBrokerPayload(
                "Alpaca observation clock regressed during fill interval")
        if ((identity_before.broker, identity_before.account_id,
             native_before)
                != (identity_after.broker, identity_after.account_id,
                    native_after)):
            raise MalformedBrokerPayload(
                "Alpaca account identity changed around Activity SSE "
                "fill-interval read")

        fills: list[contract.BrokerAccountFill] = []
        for event in events:
            details = event["details"]
            previous_id = str(event.get("previous_id") or "").strip()
            execution_type = str(
                details.get("execution_type") or "").strip().lower()
            if (previous_id
                    or execution_type in {"trade_correct", "trade_bust"}):
                raise ActivityCorrectionRequiresRecovery(
                    "Activity SSE reported a correction/bust inside the "
                    "account history; append-only fill evidence is refused",
                    raw_event=event)
            if str(event.get("activity_type") or "").upper() != "TRD":
                continue
            if execution_type not in {"fill", "partial_fill"}:
                raise MalformedBrokerPayload(
                    "TRD Activity SSE event has an unsupported or missing "
                    f"execution_type {execution_type or '<missing>'!r}",
                    raw_event=event)

            event_id = str(event["event_id"])
            ref_id = str(event["ref_id"])
            order_id = str(details.get("order_id") or "").strip()
            asset_id = str(details.get("asset_id") or "").strip()
            symbol = str(details.get("symbol") or "").strip()
            side = str(details.get("side") or "").strip().lower()
            if not order_id:
                raise MalformedBrokerPayload(
                    f"TRD Activity SSE {event_id} omitted details.order_id",
                    raw_event=event)
            if not asset_id or not symbol or side not in {"buy", "sell"}:
                raise MalformedBrokerPayload(
                    f"TRD Activity SSE {event_id} omitted native asset/"
                    "symbol/side identity", raw_event=event)
            client_value = details.get("client_order_id")
            client_key = (None if client_value is None else
                          str(client_value).strip())
            if client_value is not None and not client_key:
                raise MalformedBrokerPayload(
                    f"TRD Activity SSE {event_id} has an empty "
                    "details.client_order_id", raw_event=event)

            try:
                quantity = _required_dec(
                    event.get("qty"), where=f"TRD {event_id} qty")
                price = _required_dec(
                    event.get("price"), where=f"TRD {event_id} price")
            except MalformedBrokerPayload as exc:
                raise MalformedBrokerPayload(str(exc), raw_event=event) from exc
            if quantity <= 0 or price <= 0:
                raise MalformedBrokerPayload(
                    f"TRD Activity SSE {event_id} quantity and price must "
                    "be positive", raw_event=event)
            try:
                executed_at = _required_aware_ts(
                    event.get("executed_at"),
                    where=f"TRD {event_id} executed_at")
            except MalformedBrokerPayload as exc:
                raise MalformedBrokerPayload(str(exc), raw_event=event) from exc
            if executed_at > processed_through:
                raise MalformedBrokerPayload(
                    f"TRD Activity SSE {event_id} executes after the "
                    "fixed processed-through boundary", raw_event=event)
            if executed_at < requested_floor:
                continue
            fills.append(contract.BrokerAccountFill(
                activity_id=ref_id,
                broker_order_id=order_id,
                client_key=client_key,
                quantity=quantity,
                price=price,
                filled_at=executed_at,
                raw=dict(event),
            ))

        fills.sort(key=lambda fill: (fill.filled_at, fill.activity_id))
        upper_event_id = (
            str(events[-1]["event_id"]) if events else "<EMPTY>")
        return contract.BrokerFillIntervalEvidence(
            identity=identity_before,
            requested_session=session,
            interval_start=requested_floor,
            processed_through=processed_through,
            fills=tuple(fills),
            completeness=contract.Completeness.COMPLETE,
            source=ACTIVITY_FILL_INTERVAL_SOURCE,
            semantics=ACTIVITY_FILL_INTERVAL_SEMANTICS,
            request_started_at=request_started_at,
            request_completed_at=request_completed_at,
            query=(
                ("endpoint", "/v2beta1/events/activities"),
                ("since", _ACTIVITY_BUSINESS_TIME_FLOOR.isoformat()),
                ("until", processed_through.isoformat()),
                ("upper_event_id", upper_event_id),
            ),
            raw={
                "events": [dict(event) for event in events],
                "upper_event_id": upper_event_id,
                "fixed_frontier_replayed": False,
                "bounded_snapshot_replayed": True,
                "late_publication_finality": False,
                "nas_acceptance_required": True,
            },
        )

    async def candidate_fill_interval_evidence(
            self, *, session: date,
            interval_start: datetime
            ) -> contract.BrokerFillIntervalEvidence:
        """Explicit acceptance-harness spelling for the guarded method."""
        return await self.account_fill_interval_evidence(
            session=session, interval_start=interval_start)

    @property
    def supports_owned_order_fills(self) -> bool:
        from sentinel.trading_environment import TradingEnvironment
        return self.financial_activity_sse and self.environment is TradingEnvironment.PAPER

    async def owned_order_fills(self, *, orders, identity, through):
        """Read positive executions for exact current PAPER orders."""
        if not self.supports_owned_order_fills:
            raise BrokerAuthorityRefused("owned order fill evidence is PAPER-only")
        orders = tuple(orders)
        if not orders or any(order.submitted_at is None for order in orders):
            raise MalformedBrokerPayload("owned fill read requires exact order submission clocks")
        first = min(order.submitted_at for order in orders).astimezone(timezone.utc)
        after = first.replace(hour=0, minute=0, second=0, microsecond=0)
        events = await self._bounded_activity_events(
            after=after, through=through, expected_identity=identity)
        order_ids = {order.broker_order_id for order in orders}
        client_keys = {order.client_key for order in orders}
        selected = tuple(event for event in events
                         if str(event.get("activity_type") or "").upper() == "TRD"
                         and (str(event["details"].get("order_id") or "").strip() in order_ids
                              or str(event["details"].get("client_order_id") or "").strip() in client_keys))
        from sentinel.execution.alpaca_trade_amendments import active_native_fills
        return active_native_fills(selected, account_uuid=identity.raw["id"],
                                   decode_fill=self._activity_execution_fill)

    @staticmethod
    def _activity_execution_fill(event, *, amendment=False):
        from sentinel.execution.alpaca_trade_amendments import asset_id as trade_asset_id
        details = event["details"]
        execution_type = str(details.get("execution_type") or "").lower()
        if not amendment and (event.get("previous_id") or execution_type in {"trade_correct", "trade_bust"}):
            raise ActivityCorrectionRequiresRecovery(
                "trade correction/bust cannot be flattened into an append-only fill history",
                raw_event=event)
        order_id = str(details.get("order_id") or "").strip()
        asset_id = str(trade_asset_id(event, details) or "").strip()
        side = str(details.get("side") or "").lower()
        allowed = {"trade_correct"} if amendment else {"fill", "partial_fill"}
        if (execution_type not in allowed
                or not order_id or not asset_id or side not in {"buy", "sell"}):
            raise MalformedBrokerPayload(
                "TRD native order/asset/side/execution type is missing or unsupported", raw_event=event)
        try:
            # The public correction contract does not establish whether the
            # amount is a net adjustment or the replacement's full cash leg.
            raw_cash = None if amendment else event.get("net_amount")
            return NativeBrokerFill(
                activity_id=str(event["ref_id"]), asset_id=asset_id,
                side=Side.BUY if side == "buy" else Side.SELL, raw=dict(event),
                client_key=(str(details["client_order_id"]) if details.get("client_order_id") else None),
                broker_order_id=order_id, quantity=_required_dec(event.get("qty"), where="TRD qty"),
                price=_required_dec(event.get("price"), where="TRD price"),
                filled_at=_required_aware_ts(event.get("executed_at"), where="TRD execution time"),
                cash_amount=(None if raw_cash is None else
                             _required_dec(raw_cash, allow_negative=True, where="TRD net_amount")))
        except (MalformedBrokerPayload, ValueError) as exc:
            raise MalformedBrokerPayload(str(exc), raw_event=event) from exc

    async def _recent_fills_bounded(
            self, since: datetime,
            through: Optional[datetime]) -> Sequence[contract.BrokerFill]:
        upper = through or datetime.now(timezone.utc)
        requested_floor = _required_aware_ts(
            since, where="fill activity lower boundary")
        if requested_floor > upper:
            raise MalformedBrokerPayload(
                "fill activity lower boundary exceeds upper boundary")
        # Terminal recovery cannot resume fill publication by business
        # timestamp: a fill may be backfilled after the durable terminal
        # watermark with an older ``at``/``executed_at``. Until fill
        # recovery owns its own durable event_id cursor, a bounded recovery
        # read deliberately traverses the complete Activity-SSE lifetime.
        # The unbounded diagnostic method retains its caller's time filter.
        event_floor = (
            _ACTIVITY_BUSINESS_TIME_FLOOR
            if through is not None else requested_floor)
        events = await self._bounded_activity_events(
            after=event_floor, through=upper)
        return tuple(self._activity_execution_fill(event) for event in events
                     if str(event.get("activity_type") or "").upper() == "TRD")

    async def recent_fills(
            self, since: datetime) -> Sequence[contract.BrokerFill]:
        # Method remains available for diagnostics/reconciliation, but the
        # capability flag is intentionally false because a correction/bust
        # produces an explicit refusal rather than a lossy accounting row.
        return await self._recent_fills_bounded(
            since, datetime.now(timezone.utc))

    async def legacy_rest_recent_fills_probe(
            self, since: datetime) -> Sequence[contract.BrokerFill]:
        """Raw Account Activities REST fallback, diagnostic only."""
        return await self._rest_recent_fills(since, None)

# Public adapter identity. Existing importers continue to ask for
# AlpacaExecutionBroker and receive the complete final class directly.
AlpacaExecutionBroker = FinancialGradeAlpacaExecutionBroker

def database_incarnation(conn, *, initialize: bool = True):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT (pg_control_system()).system_identifier::text,"
            " (pg_control_checkpoint()).timeline_id")
        system_identifier, timeline_id = cur.fetchone()
        cur.execute(
            "SELECT takeover_epoch,updated_at,broker,broker_account_id"
            " FROM sentinel_account_binding WHERE id=1")
        binding_row = cur.fetchone()
    if binding_row is None:
        raise RuntimeError("database incarnation check has no account binding")
    current = {
        "kind": "broker-recovery-db-incarnation/v1",
        "system_identifier": str(system_identifier),
        "timeline_id": int(timeline_id),
        "takeover_epoch": int(binding_row[0]),
    }
    with conn.cursor() as cur:
        cur.execute(
            "SELECT state FROM sentinel_processed_sessions"
            " WHERE cursor_name=%s",
            (_DB_INCARCERATION_CURSOR,),
        )
        row = cur.fetchone()
    if row is None:
        if not initialize:
            return None, current, binding_row
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO sentinel_processed_sessions"
                " (cursor_name,session,state) VALUES (%s,CURRENT_DATE,%s::jsonb)",
                (_DB_INCARCERATION_CURSOR,
                 json.dumps(current, sort_keys=True)),
            )
        conn.commit()
        return current, current, binding_row
    prior = _loads_state(row[0], where="database incarnation cursor")
    expected_keys = {"kind", "system_identifier", "timeline_id", "takeover_epoch"}
    if (set(prior) != expected_keys
            or prior.get("kind") != "broker-recovery-db-incarnation/v1"):
        raise RuntimeError("database incarnation cursor has unknown shape")
    return prior, current, binding_row

def _base_restore_increase_fence_reason(conn, deployment, today: date) -> str:
    prior, current, binding_row = database_incarnation(conn)
    assert prior is not None
    bound_epoch = int(binding_row[0])
    updated_at = binding_row[1]
    if not isinstance(updated_at, datetime) or updated_at.tzinfo is None:
        return "durable account binding has no trustworthy takeover timestamp"
    if (str(binding_row[2]) != deployment.broker
            or str(binding_row[3]) != deployment.broker_account_id
            or bound_epoch != deployment.takeover_epoch):
        return "execution deployment does not match the durable account binding"

    changed = (
        prior["system_identifier"] != current["system_identifier"]
        or int(prior["timeline_id"]) != int(current["timeline_id"])
    )
    if changed:
        if bound_epoch <= int(prior["takeover_epoch"]):
            return (
                "PostgreSQL incarnation/timeline changed since the last "
                "broker-recovery anchor. An explicit adopt-restored-account "
                "takeover is required before any exposure increase")
        # The operator acknowledged this new physical DB incarnation by
        # advancing the takeover epoch. Bind the new anchor to that epoch.
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE sentinel_processed_sessions SET session=CURRENT_DATE,"
                " state=%s::jsonb,updated_at=NOW() WHERE cursor_name=%s",
                (json.dumps(current, sort_keys=True),
                 _DB_INCARCERATION_CURSOR),
            )
        conn.commit()

    # The predecessor can still have an omitted working order after an
    # acknowledged takeover. Sentinel submits DAY orders only. Refuse BUYs
    # through the adoption calendar date; the next XNYS session is therefore
    # after every predecessor DAY order's contractual expiry boundary.
    if bound_epoch > 1 and today <= updated_at.date():
        return (
            "restored-account takeover occurred on "
            f"{updated_at.date().isoformat()}; exposure increases wait "
            "until a later session so predecessor DAY orders cannot remain "
            "executable even if Alpaca open-order enumeration omitted one")
    return ""

class UpgradeRestoreFence(Enum):
    MISSING_ACCOUNT_BINDING = "restore-grade recovery has no durable account binding"
    PURCHASES_REQUIRE_DATABASE_ANCHOR = (
        "backup-capable behavioral database predates the physical "
        "incarnation anchor. One explicit adopt-restored-account "
        "takeover is required before exposure increases; this prevents "
        "an already-restored database from silently self-certifying")


def upgrade_restore_fence(conn) -> UpgradeRestoreFence | None:
    """Observe the operator repair prerequisite without initializing an anchor."""
    from sentinel import local_paper
    from sentinel.backup_runtime_authority import _live_origin_selected
    if not _live_origin_selected() and local_paper.backups_suspended_for_account(conn):
        return None
    with conn.cursor() as cur:
        cur.execute(
            "SELECT state FROM sentinel_processed_sessions"
            " WHERE cursor_name=%s",
            (_DB_CURSOR,),
        )
        anchor = cur.fetchone()
        cur.execute(
            "SELECT takeover_epoch FROM sentinel_account_binding WHERE id=1")
        bound = cur.fetchone()
        if bound is None:
            return UpgradeRestoreFence.MISSING_ACCOUNT_BINDING
        if anchor is not None or int(bound[0]) > 1:
            return None
        cur.execute(
            "SELECT to_regclass('public.sentinel_backup_recovery_markers')")
        marker_relation = cur.fetchone()[0]
        if marker_relation is not None:
            cur.execute("SELECT EXISTS(SELECT 1 FROM sentinel_backup_recovery_markers)")
            if cur.fetchone()[0]:
                return UpgradeRestoreFence.PURCHASES_REQUIRE_DATABASE_ANCHOR
    return None


def upgrade_restore_reason(conn) -> str:
    fence = upgrade_restore_fence(conn)
    return fence.value if fence is not None else ""

def postmaster_day_order_fence_reason(
        conn, today, *, recovery_generation=None) -> str:
    from sentinel import local_paper
    from sentinel.backup_runtime_authority import _live_origin_selected
    if not _live_origin_selected() and local_paper.backups_suspended_for_account(conn):
        return ""
    try:
        opened, closed = calendar.session_window(today)
    except calendar.NonSessionDate:
        # Non-session dates are already non-executable at the paper gateway;
        # this fence does not manufacture a calendar answer.
        return ""
    except Exception as exc:                                  # noqa: BLE001
        requested = getattr(today, "isoformat", lambda: str(today))()
        return (
            "restore-grade DAY-order recovery cannot evaluate its XNYS "
            "calendar fence; exposure increases are blocked: "
            f"calendar={calendar.calendar_version()}, session={requested}, "
            f"recovery_generation={recovery_generation}, "
            f"error={type(exc).__module__}.{type(exc).__qualname__}: {exc}")
    with conn.cursor() as cur:
        cur.execute("SELECT pg_postmaster_start_time()")
        row = cur.fetchone()
    if row is None or row[0] is None:
        return (
            "PostgreSQL start time is unavailable; restore-grade unknown "
            "DAY-order recovery cannot authorize exposure increases")
    started = row[0]
    if started.tzinfo is None:
        return (
            "PostgreSQL start time is timezone-naive; restore-grade unknown "
            "DAY-order recovery cannot authorize exposure increases")
    started = started.astimezone(opened.tzinfo)
    if opened <= started < closed:
        return (
            "PostgreSQL restarted during XNYS session "
            f"{today.isoformat()} at {started.isoformat()}. Exposure "
            "increases wait for a later session so any broker DAY order "
            "missing from a restored journal must have expired")
    return ""

def provenance_name(seq: int) -> str:
    return f"{_PROVENANCE_PREFIX}{int(seq)}"

def witness_name(broker_name: str, account_id: str) -> str:
    return f"{_WITNESS_PREFIX}{broker_name}:{account_id}"

def load_provenance(conn, seq: int) -> dict:
    return journal.load_observation_payload(conn, seq)

def durable_covers_observed(*, command_row, observed_order: dict,
                           historical_terms: bool = False) -> bool:
    terms = OrderTerms.from_dict(_json(command_row[9], where='durable order terms'))
    if historical_terms:
        if terms != OrderTerms() or 'order_terms' in observed_order:
            return False
    elif (observed_order.get('order_terms') is None
          or OrderTerms.from_dict(observed_order['order_terms']) != terms):
        return False
    state = CommandState(str(command_row[5]))
    observed_state = CommandState(str(observed_order.get("state")))
    durable_filled = Decimal(str(command_row[7]))
    observed_filled = Decimal(
        str(observed_order.get("filled_quantity") or "0"))
    if durable_filled < observed_filled:
        return False
    # Terminal broker evidence must have been synchronized exactly. A
    # terminal command cannot legitimately move again later, so this check
    # remains stable forever.
    if observed_state in TERMINAL and state is not observed_state:
        return False
    # Nonterminal positive broker evidence cannot still be represented as a
    # local pre-transport state. Any later broker-facing/UNKNOWN state is a
    # processed state and may legitimately progress after this witness.
    if state in {CommandState.PLANNED, CommandState.SEND_PENDING}:
        return False
    return True

def completion_proof(conn, through: datetime):
    through = journal._aware_utc(through, "terminal recovery witness")
    broker_name, account_id, _ = journal._terminal_recovery_binding(conn)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT seq,observed_at FROM sentinel_observations"
            " WHERE terminal_recovery_through=%s AND completeness='COMPLETE'"
            " ORDER BY seq DESC",
            (through,),
        )
        candidates = cur.fetchall()

    for seq_raw, observed_at in candidates:
        seq = int(seq_raw)
        try:
            provenance = load_provenance(conn, seq)
        except RuntimeError:
            continue
        if (provenance.get("broker") != broker_name
                or provenance.get("account_id") != account_id
                or provenance.get("terminal_recovery_through")
                != through.isoformat()
                or provenance.get("completeness") != "COMPLETE"):
            continue

        immutable_commands = []
        complete = True
        historical_terms = provenance.get('kind') == 'broker-observation/v4'
        for order in provenance.get("orders", []):
            key = order.get("client_key")
            if not is_sentinel_key(key):
                continue
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT security_id,symbol,broker_instrument_id,side,"
                    " quantity,state,broker_order_id,filled_quantity,"
                    " filled_average_price,order_terms,notional FROM sentinel_commands"
                    " WHERE client_key=%s",
                    (key,),
                )
                command = cur.fetchone()
            if command is None:
                complete = False
                break
            immutable = {
                "client_key": str(key),
                "security_id": str(command[0]),
                "symbol": str(command[1]),
                "broker_id": None if command[2] is None else str(command[2]),
                "side": str(command[3]),
                "quantity": None if command[4] is None else decimal_text(command[4]),
                **({"notional": decimal_text(command[10])} if command[10] is not None else {}),
                "broker_order_id": (
                    None if command[6] is None else str(command[6])),
            }
            observed_immutable = {
                "client_key": str(key),
                "security_id": str(order.get("security_id")),
                "symbol": str(order.get("symbol")),
                "broker_id": order.get("broker_id"),
                "side": str(order.get("side")),
                "quantity": None if order.get("quantity") is None else decimal_text(order["quantity"]),
                **({"notional": decimal_text(order["notional"])} if order.get("notional") is not None else {}),
                "broker_order_id": str(order.get("broker_order_id")),
            }
            if not historical_terms:
                immutable['order_terms'] = OrderTerms.from_dict(
                    _json(command[9], where='durable order terms')).to_dict()
                observed_immutable['order_terms'] = order.get('order_terms')
            if immutable != observed_immutable:
                complete = False
                break
            if not durable_covers_observed(
                    command_row=command, observed_order=order,
                    historical_terms=historical_terms):
                complete = False
                break
            immutable_commands.append(immutable)
        if not complete:
            continue

        evidence = {
            "kind": ("terminal-recovery-completion/v3" if historical_terms
                     else "terminal-recovery-completion/v4"),
            "observation_seq": seq,
            "observed_at": journal._aware_utc(
                observed_at, "broker observation").isoformat(),
            "processed_through": through.isoformat(),
            "provenance": provenance,
            "immutable_commands": sorted(
                immutable_commands, key=lambda item: item["client_key"]),
        }
        digest = hashlib.sha256(json.dumps(
            evidence, sort_keys=True, separators=(",", ":"),
            default=str).encode("utf-8")).hexdigest()
        return seq, digest
    return None

def strict_checkpoint(conn) -> datetime:
    broker_name, account_id, established_at = (
        journal._terminal_recovery_binding(conn))
    with conn.cursor() as cur:
        cur.execute(
            "SELECT broker,broker_account_id,processed_through"
            " FROM sentinel_terminal_recovery_watermark WHERE id=1")
        row = cur.fetchone()
    if row is None:
        return established_at
    if str(row[0]) != broker_name or str(row[1]) != account_id:
        raise RuntimeError(
            "terminal recovery watermark belongs to another account")
    processed = journal._aware_utc(
        row[2], "terminal recovery checkpoint")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT state FROM sentinel_processed_sessions"
            " WHERE cursor_name=%s",
            (witness_name(broker_name, account_id),),
        )
        witness_row = cur.fetchone()
    if witness_row is None:
        # v1/v2/naked timestamps are not completion authority. Replay from
        # binding establishment once and earn a v3 witness.
        return established_at
    state = _json(
        witness_row[0], where="terminal recovery completion witness")
    proof = completion_proof(conn, processed)
    if proof is None:
        raise RuntimeError(
            "terminal recovery witness has no completed broker observation")
    seq, digest = proof
    expected = {
        "kind": "terminal-recovery-witness/v3",
        "broker": broker_name,
        "account_id": account_id,
        "processed_through": processed.isoformat(),
        "observation_seq": seq,
        "completion_sha256": digest,
    }
    if state != expected:
        raise RuntimeError(
            "terminal recovery watermark/completion witness disagree")
    return processed

def strict_floor(conn) -> datetime:
    return strict_checkpoint(conn) - journal.TERMINAL_RECOVERY_OVERLAP

def strict_advance(conn, through: datetime) -> datetime:
    candidate = journal._aware_utc(
        through, "terminal recovery upper boundary")
    current = strict_checkpoint(conn)
    processed = max(current, candidate)
    broker_name, account_id, _ = journal._terminal_recovery_binding(conn)
    proof = completion_proof(conn, processed)
    if proof is None:
        raise RuntimeError(
            "terminal recovery cannot advance: every Sentinel order in "
            "the exact COMPLETE observation is not yet durably reconciled")
    seq, digest = proof
    state = {
        "kind": "terminal-recovery-witness/v3",
        "broker": broker_name,
        "account_id": account_id,
        "processed_through": processed.isoformat(),
        "observation_seq": seq,
        "completion_sha256": digest,
    }
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO sentinel_terminal_recovery_watermark"
            " (id,broker,broker_account_id,processed_through)"
            " VALUES (1,%s,%s,%s)"
            " ON CONFLICT (id) DO UPDATE SET"
            " broker=EXCLUDED.broker,broker_account_id=EXCLUDED.broker_account_id,"
            " processed_through=EXCLUDED.processed_through,updated_at=NOW()",
            (broker_name, account_id, processed),
        )
        cur.execute(
            "INSERT INTO sentinel_processed_sessions"
            " (cursor_name,session,state) VALUES (%s,%s,%s::jsonb)"
            " ON CONFLICT (cursor_name) DO UPDATE SET"
            " session=EXCLUDED.session,state=EXCLUDED.state,updated_at=NOW()",
            (witness_name(broker_name, account_id),
             processed.date().isoformat(),
             json.dumps(state, sort_keys=True)),
        )
    conn.commit()
    return processed

def execution_increase_fence_reason(*, conn, deployment, today) -> str:
    """Return the first Alpaca increase fence in certified execution order."""
    if deployment.broker not in {"alpaca", "alpaca-live"}:
        return ""
    from sentinel import local_paper
    if deployment.broker == "alpaca" and local_paper.backups_suspended_for_account(conn):
        return ""
    return (
        _base_restore_increase_fence_reason(conn, deployment, today)
        or upgrade_restore_reason(conn)
        or postmaster_day_order_fence_reason(
            conn, today, recovery_generation=deployment.takeover_epoch)
    )


def restore_increase_fence_reason(conn, deployment, today) -> str:
    """Operator diagnostic preserving the prior public precedence."""
    return (
        postmaster_day_order_fence_reason(
            conn, today, recovery_generation=deployment.takeover_epoch)
        or upgrade_restore_reason(conn)
        or _base_restore_increase_fence_reason(conn, deployment, today)
    )

__all__ = [
    "AccountBoundObservation",
    "ActivityCorrectionRequiresRecovery",
    "AlpacaExecutionBroker",
    "FinancialGradeAlpacaExecutionBroker",
    "NativeBrokerFill",
    "RestoreGradeIncreaseDeferred",
    "database_incarnation",
    "execution_increase_fence_reason",
    "postmaster_day_order_fence_reason",
    "restore_increase_fence_reason",
    "strict_advance",
    "strict_checkpoint",
    "strict_floor",
]
