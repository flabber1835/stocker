"""Qualify delayed regulatory debits without treating them as new trades."""

from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from typing import Literal
from uuid import UUID

from pydantic import Field

from .alpaca_paper import PaperReadBlocked
from .planning import Contract, Session
from .postgres import canonical_json


class Fee(Contract):
    identifier: str = Field(min_length=1)
    code: Literal["REG", "CAT", "TAF"]
    trade: Session
    posted: Session
    amount: str = Field(pattern=r"^-(0|[1-9][0-9]{0,9})[.][0-9]{2}$")
    reference: str = Field(pattern=r"^[a-f0-9]{64}$")
    order: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    max_symbol: str | None = Field(default=None, min_length=1, exclude_if=lambda v: v is None)
    max_asset: UUID | None = Field(default=None, exclude_if=lambda v: v is None)


def _require(ok):
    if not ok:
        raise PaperReadBlocked("RC1_FEE_UNCONFIRMED")


def parse(posted, row, *, bind_asset=False):
    """The activity date is the trade date. The query indexes the UTC posting."""
    from . import paper_morning

    try:
        stamp = datetime.fromisoformat(row["created_at"])
        _require(stamp.tzinfo and stamp <= paper_morning.utcnow() and stamp.astimezone(timezone.utc).date() == posted
                 and row["activity_type"] == "FEE" and row["status"] == "executed"
                 and row["currency"] == "USD")
        fee = Fee(identifier=row["id"], code=row["activity_sub_type"], trade=row["date"],
                  posted=str(posted), amount=row["net_amount"], order=row.get("order_id"),
                  max_symbol=row.get("symbol") if bind_asset else None,
                  max_asset=row.get("asset_id") if bind_asset else None,
                  reference=sha256(canonical_json(row)).hexdigest())
        _require(fee.identifier.strip() and fee.trade < posted and Decimal(fee.amount) < 0)
        return fee
    except (KeyError, TypeError, ValueError, OverflowError):
        raise PaperReadBlocked("RC1_FEE_UNCONFIRMED") from None


def read(day, activities, *, bind_asset=False):
    fees = []
    for activity in activities:
        try:
            row = json.loads(activity.content)
            if row.get("activity_type") != "FEE":
                raise PaperReadBlocked("RC1_ACTIVITY_DISCREPANCY")
            fee = parse(day, row, bind_asset=bind_asset)
            _require(fee.identifier == activity.identifier and fee.reference == activity.fingerprint)
            fees.append(fee)
        except (AttributeError, TypeError, ValueError):
            raise PaperReadBlocked("RC1_ACTIVITY_DISCREPANCY") from None
    return tuple(sorted(fees, key=lambda f: f.identifier))


def confirm(fees, day, activities):
    expected = tuple(sorted((fee for fee in fees if fee.posted == day), key=lambda f: f.identifier))
    bound = any(f.max_asset or f.max_symbol for f in expected)
    _require(expected == read(day, activities, bind_asset=bound))


def total(fees, close, opening):
    _require(len({f.identifier for f in fees}) == len(fees))
    for code in {fee.code for fee in fees}:
        orders = [fee.order for fee in fees if fee.code == code]
        if len(orders) > 1:
            _require(all(order and order.int for order in orders) and len(set(orders)) == len(orders))
    _require(all(f.trade == close < f.posted <= opening and Decimal(f.amount) < 0 for f in fees))
    return sum(Decimal(f.amount) for f in fees)
