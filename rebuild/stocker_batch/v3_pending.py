"""Unpriced cash rights. Only validated market evidence may create these records."""

from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
import json
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from .planning import Contract, PlanningRefused, session_input
from .ranking import Name
from .v3_entries import Amount

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Rate = Annotated[Amount, Field(max_digits=45, decimal_places=21)]


def invalid():
    return PlanningRefused("RC1_PENDING_DIVIDEND_INVALID", "Verify the complete dated cash group")


class Source(Contract):
    provider_id: UUID
    payable: date
    rate: Rate
    fingerprint: Digest


class Notice(Contract):
    kind: Literal["pending_dividend"] = "pending_dividend"
    security_id: Name
    asset_id: UUID
    cusip: str
    ex: date
    sources: Annotated[tuple[Source, ...], Field(min_length=1)]
    prices: Digest
    confirmed_price: StrictBool

    @model_validator(mode="after")
    def complete(self):
        from .rc1_evidence import valid_cusip

        ids = [s.provider_id for s in self.sources]
        if (not self.asset_id.int or not valid_cusip(self.cusip)
                or ids != sorted(set(ids)) or not ids[0].int
                or len({s.fingerprint for s in self.sources}) != len(ids)
                or any(s.payable < self.ex or s.rate.as_tuple().exponent < -21 for s in self.sources)
                or self.confirmed_price and not distinct((s.payable, s.rate) for s in self.sources)):
            raise invalid()
        return self

    def digest(self):
        data = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), allow_nan=False)
        return sha256(data.encode()).hexdigest()

    def total(self):
        with localcontext() as ctx:
            ctx.prec = 64
            total = sum(s.rate for s in self.sources)
        if Fraction(total) != sum(Fraction(s.rate) for s in self.sources):
            raise invalid()
        return total


class Right(Contract):
    notice: Notice
    shares: Amount


class Release(Contract):
    kind: Literal["dividend_release"] = "dividend_release"
    security_id: Name
    ex: date
    origin: Digest
    proof: Digest
    per_share: Amount
    known: date


def distinct(terms):
    """Reject possible aliases even if source IDs or reported precision differ."""
    intervals = []
    for day, rate in terms:
        if not rate.is_finite() or rate <= 0 or rate.adjusted() >= 24 or rate.as_tuple().exponent < -21:
            raise invalid()
        half = Fraction(1, 2 * 10 ** max(0, -rate.as_tuple().exponent))
        intervals.append((day, Fraction(rate) - half, Fraction(rate) + half))
    intervals.sort()
    return all(day != other or high < low
               for (day, _, high), (other, low, _) in zip(intervals, intervals[1:]))


def _sources(sid, cusip, ticker, session, rows):
    from . import rc1_actions
    from .rc1_formation_dividends import _component

    result = []
    for row in rows:
        if not isinstance(row, dict) or row.keys() - {
                "id", "symbol", "cusip", "rate", "special", "foreign", "currency", "record_date",
                "ex_date", "payable_date", "effective_date", "process_date", "declaration_date",
                "sub_type", "due_bill_on_date", "due_bill_off_date", "due_bill_redemption_date"}:
            raise invalid()
        event = _component(("cash_dividends", row, True), ticker, session, sid, grouped=True)
        if (event.source != row["id"] or row["cusip"] != cusip or row["special"]
                or row.get("record_date") != str(session)):
            raise invalid()
        result.append(Source(provider_id=row["id"], payable=session_input(row["payable_date"]),
                             rate=row["rate"], fingerprint=rc1_actions.fingerprint("cash_dividends", row)))
    if not any(row["foreign"] for row in rows):
        raise invalid()
    return tuple(sorted(result, key=lambda s: s.provider_id))


def match(notice, session, listing, rows):
    """Bind all dated source rows again at preparation and recovery."""
    if (notice.ex != session or listing.session != session or notice.asset_id != listing.asset_id
            or notice.cusip != listing.cusip
            or notice.sources != _sources(notice.security_id, listing.cusip, listing.ticker, session, rows)
            or notice.confirmed_price and not all(row["foreign"] for row in rows)):
        raise invalid()


def notice(sid, asset_id, cusip, ticker, session, rows, previous_close, prior_scale, ex_scale, price_digest):
    """A valid cash observation may still have no independently provable value."""
    from .rc1_formation_dividends import confirm_gross

    sources = _sources(sid, cusip, ticker, session, rows)
    if (not isinstance(previous_close, Decimal) or not previous_close.is_finite() or previous_close <= 0
            or not 0 < prior_scale[0] < prior_scale[1] or not 0 < ex_scale[0] < ex_scale[1]
            or prior_scale[0] >= ex_scale[1]):
        raise invalid()
    rates = [Fraction(s.rate) for s in sources]
    confirmed = all(row["foreign"] for row in rows) and distinct((s.payable, s.rate) for s in sources)
    try:
        confirm_gross(previous_close, sum(rates), prior_scale, ex_scale,
                      minimum=min(rates) if len(rates) > 1 else None)
    except PlanningRefused:
        confirmed = False
    return Notice(security_id=sid, asset_id=asset_id, cusip=cusip, ex=session,
                  sources=sources, prices=price_digest, confirmed_price=confirmed)
