"""Read a bound Alpaca PAPER account once."""

from decimal import Decimal
from http.client import HTTPException
import json
import os
from typing import Annotated, Literal
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, Field, TypeAdapter, ValidationError

from .planning import decimal_input

PAPER_ORIGIN = "https://paper-api.alpaca.markets"
PAPER_BINDINGS = (
    "STOCKER_ALPACA_PAPER_KEY_ID",
    "STOCKER_ALPACA_PAPER_SECRET_KEY",
    "STOCKER_ALPACA_PAPER_ACCOUNT_ID",
)
OPEN_ORDER_LIMIT = 500
REQUEST_TIMEOUT = 10
FiniteDecimal = Annotated[Decimal, BeforeValidator(decimal_input), Field(allow_inf_nan=False)]
NonEmptyText = Annotated[str, Field(min_length=1)]


class PaperAccount(BaseModel):
    id: UUID
    currency: Literal["USD"]
    cash: FiniteDecimal


class PaperPosition(BaseModel):
    symbol: NonEmptyText
    shares: FiniteDecimal = Field(validation_alias="qty")
    side: Literal["long", "short"]


class PaperOrder(BaseModel):
    id: UUID
    client_order_id: NonEmptyText
    symbol: NonEmptyText
    side: Literal["buy", "sell"]
    status: NonEmptyText


POSITIONS = TypeAdapter(list[PaperPosition])
ORDERS = TypeAdapter(list[PaperOrder])


class PaperReadBlocked(Exception):
    pass


class RefuseRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def observe_paper() -> dict:
    key_id, secret, expected_id = (os.getenv(name, "").strip() for name in PAPER_BINDINGS)
    if not (key_id and secret and expected_id):
        missing = [name for name, value in zip(PAPER_BINDINGS, (key_id, secret, expected_id)) if not value]
        return {"status": "blocked", "reason": "PAPER_BINDING_MISSING", "missing": missing}
    try:
        account_id = UUID(expected_id)
    except ValueError:
        return {"status": "blocked", "reason": "PAPER_ACCOUNT_ID_INVALID"}
    if account_id.int == 0:
        return {"status": "blocked", "reason": "PAPER_ACCOUNT_ID_INVALID"}

    opener = build_opener(RefuseRedirects)

    def get(path):
        request = Request(f"{PAPER_ORIGIN}{path}", headers={"Accept": "application/json"}, method="GET")
        request.add_unredirected_header("APCA-API-KEY-ID", key_id)
        request.add_unredirected_header("APCA-API-SECRET-KEY", secret)
        try:
            with opener.open(request, timeout=REQUEST_TIMEOUT) as response:
                return json.load(response)
        except HTTPError as error:
            error.close()
            reason = "PAPER_ACCESS_DENIED" if error.code in (401, 403) else "PAPER_BROKER_UNAVAILABLE"
            raise PaperReadBlocked(reason) from None
        except (OSError, HTTPException):
            raise PaperReadBlocked("PAPER_BROKER_UNAVAILABLE") from None
        except (ValueError, RecursionError):
            raise PaperReadBlocked("PAPER_RESPONSE_INVALID") from None

    try:
        account = PaperAccount.model_validate(get("/v2/account"))
        if account.id != account_id:
            return {"status": "blocked", "reason": "PAPER_ACCOUNT_MISMATCH"}
        positions = POSITIONS.validate_python(get("/v2/positions"))
        open_orders = get(f"/v2/orders?status=open&limit={OPEN_ORDER_LIMIT}")
        if isinstance(open_orders, list) and len(open_orders) >= OPEN_ORDER_LIMIT:
            return {"status": "blocked", "reason": "PAPER_OPEN_ORDERS_INCOMPLETE"}
        orders = ORDERS.validate_python(open_orders)
    except ValidationError:
        return {"status": "blocked", "reason": "PAPER_RESPONSE_INVALID"}
    except PaperReadBlocked as error:
        return {"status": "blocked", "reason": str(error)}

    return {
        "status": "observed", "cash_usd": str(account.cash),
        "positions": [position.model_dump(mode="json") for position in positions],
        "open_orders": [order.model_dump(mode="json") for order in orders],
    }
