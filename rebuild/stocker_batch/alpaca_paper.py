"""Talk to the bound Alpaca PAPER account over HTTPS."""

from decimal import Decimal
from http.client import HTTPException
import json
import os
from typing import Annotated, Literal
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from pydantic import AfterValidator, BaseModel, BeforeValidator, Field, TypeAdapter, ValidationError, field_validator

from .planning import DECIMAL_JSON, decimal_input
from .json_fields import unique_keys

PAPER_ORIGIN = "https://paper-api.alpaca.markets"
PAPER_BINDINGS = (
    "STOCKER_ALPACA_PAPER_KEY_ID",
    "STOCKER_ALPACA_PAPER_SECRET_KEY",
    "STOCKER_ALPACA_PAPER_ACCOUNT_ID",
)
OPEN_ORDER_LIMIT = 500
REQUEST_TIMEOUT = 10
REPLACEMENT_STATES = {"replaced", "pending_replace"}
FiniteDecimal = Annotated[Decimal, BeforeValidator(decimal_input), Field(allow_inf_nan=False)]
NonEmptyText = Annotated[str, Field(min_length=1)]


def _equity_scale(value: Decimal) -> Decimal:
    # Normalizing in the current decimal context can hide nonzero low digits.
    _, digits, exponent = value.as_tuple()
    if exponent < -18 and any(digits[exponent + 18:]):
        raise ValueError("closing equity exceeds 18 decimal places")
    return value


ClosingEquity = Annotated[Decimal, Field(gt=0, lt=10**11, allow_inf_nan=False),
                          BeforeValidator(decimal_input), AfterValidator(_equity_scale), DECIMAL_JSON]


class PaperAccount(BaseModel):
    id: UUID
    currency: Literal["USD"]
    cash: FiniteDecimal


class PaperPosition(BaseModel):
    symbol: NonEmptyText
    asset_id: UUID | None = None
    shares: FiniteDecimal = Field(validation_alias="qty")
    side: Literal["long", "short"]


class PaperOrder(BaseModel):
    id: UUID
    client_order_id: NonEmptyText
    symbol: NonEmptyText
    side: Literal["buy", "sell"]
    status: NonEmptyText
    replaces: None = Field(default=None, exclude=True)
    replaced_by: None = Field(default=None, exclude=True)
    replaced_at: None = Field(default=None, exclude=True)

    @field_validator("status")
    @classmethod
    def original_order(cls, status: str) -> str:
        if status in REPLACEMENT_STATES:
            raise ValueError("Order replacement requires review")
        return status


POSITIONS = TypeAdapter(list[PaperPosition])
ORDERS = TypeAdapter(list[PaperOrder])


class PaperReadBlocked(Exception):
    pass


def check_equity(row, account_id):
    """Bind optional broker fields before the wire model can discard them."""
    if isinstance(row, dict):
        if "account_id" in row and parse_nonzero_uuid(row["account_id"]) != account_id:
            raise PaperReadBlocked("PAPER_ACCOUNT_MISMATCH")
        if row.get("asset_class", "us_equity") != "us_equity":
            raise PaperReadBlocked("PAPER_ASSET_ID_MISMATCH")


class RefuseRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class PaperClient:
    def __init__(self, key_id: str, secret: str, account_id: UUID):
        self.account_id = account_id
        self._key_id = key_id
        self._secret = secret
        self._opener = build_opener(RefuseRedirects)
        self.opening_budget = None

    def request(self, path: str, *, order: dict | None = None, allow_missing: bool = False):
        budget = self.opening_budget
        started = budget.charge() if budget is not None else None
        result = self._request(path, order=order, allow_missing=allow_missing)
        if budget is not None and order is None:
            budget.pace(started)
        return result

    def _request(self, path: str, *, order: dict | None, allow_missing: bool):
        headers = {"Accept": "application/json"}
        if order is not None:
            headers["Content-Type"] = "application/json"
        data = json.dumps(order).encode() if order is not None else None
        request = Request(f"{PAPER_ORIGIN}{path}", headers=headers, data=data)
        request.add_unredirected_header("APCA-API-KEY-ID", self._key_id)
        request.add_unredirected_header("APCA-API-SECRET-KEY", self._secret)
        try:
            with self._opener.open(request, timeout=REQUEST_TIMEOUT) as response:
                payload = json.load(response, object_pairs_hook=unique_keys)
                if allow_missing and payload is None:
                    raise PaperReadBlocked("PAPER_RESPONSE_INVALID")
                return payload
        except HTTPError as error:
            error.close()
            if allow_missing and error.code == 404:
                return None
            reason = "PAPER_ACCESS_DENIED" if error.code in (401, 403) else "PAPER_BROKER_UNAVAILABLE"
            raise PaperReadBlocked(reason) from None
        except (OSError, HTTPException):
            raise PaperReadBlocked("PAPER_BROKER_UNAVAILABLE") from None
        except (ValueError, RecursionError):
            raise PaperReadBlocked("PAPER_RESPONSE_INVALID") from None

    def account(self, model: type[PaperAccount] = PaperAccount) -> PaperAccount:
        account = model.model_validate(self.request("/v2/account"))
        if account.id != self.account_id:
            raise PaperReadBlocked("PAPER_ACCOUNT_MISMATCH")
        return account

    def positions(self) -> list[PaperPosition]:
        rows = self.request("/v2/positions")
        if isinstance(rows, list):
            for row in rows:
                check_equity(row, self.account_id)
        return POSITIONS.validate_python(rows)

    def open_orders(self) -> list[PaperOrder]:
        open_orders = self.request(f"/v2/orders?status=open&limit={OPEN_ORDER_LIMIT}")
        if isinstance(open_orders, list) and len(open_orders) >= OPEN_ORDER_LIMIT:
            raise PaperReadBlocked("PAPER_OPEN_ORDERS_INCOMPLETE")
        if isinstance(open_orders, list):
            for row in open_orders:
                check_equity(row, self.account_id)
        return ORDERS.validate_python(open_orders)


def parse_nonzero_uuid(value: object) -> UUID | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = UUID(value.strip())
    except ValueError:
        return None
    return parsed if parsed.int else None


def client_from_environment() -> PaperClient | dict:
    key_id, secret, expected_id = (os.getenv(name, "").strip() for name in PAPER_BINDINGS)
    if not (key_id and secret and expected_id):
        missing = [name for name, value in zip(PAPER_BINDINGS, (key_id, secret, expected_id)) if not value]
        return {"status": "blocked", "reason": "PAPER_BINDING_MISSING", "missing": missing}
    account_id = parse_nonzero_uuid(expected_id)
    if account_id is None:
        return {"status": "blocked", "reason": "PAPER_ACCOUNT_ID_INVALID"}
    return PaperClient(key_id, secret, account_id)


def observe_paper() -> dict:
    client = client_from_environment()
    if isinstance(client, dict):
        return client

    try:
        account = client.account()
        positions = client.positions()
        orders = client.open_orders()
    except ValidationError:
        return {"status": "blocked", "reason": "PAPER_RESPONSE_INVALID"}
    except PaperReadBlocked as error:
        return {"status": "blocked", "reason": str(error)}

    return {
        "status": "observed", "cash_usd": str(account.cash),
        "positions": [position.model_dump(mode="json", exclude={"asset_id"}) for position in positions],
        "open_orders": [order.model_dump(mode="json") for order in orders],
    }
