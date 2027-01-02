"""Reconcile a complete simulated posting day without charging the ledger again."""

from datetime import date, datetime
from decimal import Decimal
import json
import re
from typing import Literal
from uuid import UUID

from pydantic import Field, field_validator

from stocker_batch.planning import closing_calendar

from . import guard


class FillStamp(guard.Record):
    key: str = Field(pattern=r"^[ -~]{3,160}$")
    order: UUID
    digest: guard.Digest


class Carry(guard.Record):
    """Canonical daily slices of two independently acquired synthetic histories."""
    anchor: guard.Digest
    projection: guard.Digest
    fee_hash: guard.Digest
    terms: tuple[str, ...] = Field(max_length=100)
    first: tuple[str, ...] = Field(max_length=500)
    second: tuple[str, ...] = Field(max_length=500)
    first_at: datetime
    second_at: datetime
    observed: datetime
    received: datetime
    cash: guard.Money
    power: guard.Money
    activities: int = Field(ge=0, lt=200)
    payments: tuple[guard.Digest, ...] = Field(max_length=500)
    fills: tuple[FillStamp, ...] = Field(max_length=200)

    @property
    def credit(self) -> Decimal:
        # Provisional arithmetic during claim replay. Execution recovery must also
        # match every original row to the earned right before committing.
        from . import inventory
        amounts = (inventory._amount(json.loads(row)["net_amount"]) for row in self.first)
        return guard.fixed(sum(amounts, guard.ZERO), 2)


class Debit(guard.Record):
    key: str = Field(pattern=r"^[!-~]{1,160}$")
    kind: Literal["FEE"]
    subtype: Literal["SEC", "REG", "CAT", "TAF"]
    currency: Literal["USD"]
    status: Literal["executed"]
    net: Decimal = Field(lt=0, max_digits=18, decimal_places=2, allow_inf_nan=False)
    created: datetime

    @field_validator("net", mode="before")
    @classmethod
    def _cents(cls, value, info):
        if info.mode == "json":
            # Never round a binary JSON number into a matching debit.
            if type(value) is not str or not re.fullmatch(r"-(?:0|[1-9][0-9]{0,15})\.[0-9]{2}", value):
                raise ValueError("Invalid posting amount")
            value = Decimal(value)
        return guard.fixed(value, 2)

    @field_validator("created", mode="before")
    @classmethod
    def _created(cls, value, info):
        if info.mode == "json":
            value, offset = guard.fill_time(value)
            if offset:
                raise ValueError("Inexact posting time")
        if not guard._utc(value):
            raise ValueError("Invalid posting time")
        return value


class Statement(guard.Record):
    account: UUID
    effective: date
    plan_hash: guard.Digest
    complete: bool
    debits: tuple[Debit, ...] = Field(max_length=3)
    income: Carry | None = Field(default=None, exclude_if=lambda value: value is None)


def verify(statement: Statement, plan: guard.Plan, charges, *, earliest: datetime,
           observed: datetime, used: set[str], paired=False, income_enabled=False) -> None:
    """Consume posting identities only after every accrued type matches exactly."""
    try:
        statement = Statement.model_validate(statement)
        plan = guard.Plan.model_validate(plan)
        if ((statement.income is not None) != income_enabled or income_enabled and not paired
                or not statement.complete or not plan.account.int or statement.account != plan.account
                or statement.effective != plan.opening or statement.plan_hash != guard.fingerprint(plan)
                or type(used) is not set or not guard._utc(earliest) or not guard._utc(observed)):
            raise ValueError
        close = closing_calendar(plan.opening).session_close(plan.opening).to_pydatetime()
        start = max(close, earliest)
        if start > observed:
            raise ValueError
        pending = {}
        for code, value in (("SEC", charges.sec), ("CAT", charges.cat), ("TAF", charges.taf)):
            amount = guard.fixed(value, 2)
            if amount < 0:
                raise ValueError
            if amount:
                pending[code] = amount.copy_negate()
        keys = set()
        for debit in statement.debits:
            if paired:
                from . import inventory

                inventory._activity_key(debit.key)
            # Alpaca's REG and the original simulator's SEC settle one accrual.
            charge = "SEC" if debit.subtype == "REG" else debit.subtype
            if (debit.key in used or debit.key in keys or not start <= debit.created <= observed
                    or pending.pop(charge, None) != debit.net):
                raise ValueError
            keys.add(debit.key)
        if pending:
            raise ValueError
    except (ValueError, AttributeError, TypeError, ArithmeticError):
        raise ValueError("Unverified simulated fee statement") from None
    used.update(keys)
