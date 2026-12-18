"""Terms shared by all RC1 opening readers. No collection or settlement."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Annotated
from uuid import UUID

from pydantic import Field

from .planning import Contract, PlanningRefused, Session, session_input
from .ranking import Name
from .rc1_actions import fingerprint
from .v3_actions import Action, CashDeal, Dividend, Split
from .v3_distributions import Conversion

MERGERS = {"cash_mergers", "stock_mergers", "stock_and_cash_mergers"}


class Listing(Contract):
    session: Session
    asset_id: UUID
    issuer_id: Name
    ticker: Name
    cusip: Annotated[str, Field(pattern=r"^[A-Z0-9@#*]{9}$")]


@dataclass(frozen=True)
class Evidence:
    event: Action
    provider_id: UUID
    payable: date | None
    acquisition: str | None = None


def refuse() -> PlanningRefused:
    return PlanningRefused("RC1_ACTION_UNRESOLVED", "Review the dated security identity and action terms")


def _ratio(new, old):
    if any(not isinstance(rate, Decimal) or not rate.is_finite() or rate <= 0 for rate in (new, old)):
        raise refuse()
    with localcontext() as ctx:
        ctx.prec = 64
        ratio = new / old
    if Fraction(ratio) != Fraction(new) / Fraction(old):
        raise refuse()
    return ratio


def _terms(sid, kind, row, session, listing, identifier, change):
    if change and kind != "reverse_splits":
        raise refuse()
    if kind in ("forward_splits", "reverse_splits"):
        reverse = kind == "reverse_splits"
        ratio = _ratio(row.get("new_rate"), row.get("old_rate"))
        if change and (change.provider_id != identifier or change.ratio != ratio or "new_cusip" not in row):
            raise refuse()
        old_cusip = change.previous.cusip if change else listing.cusip
        if (row.get("ex_date") != session.isoformat() or ratio == 1 or (ratio < 1) != reverse
                or row.get("old_cusip" if reverse else "cusip") != old_cusip
                or row.get("new_symbol", listing.ticker) != listing.ticker
                or row.get("new_cusip", listing.cusip) != listing.cusip):
            raise refuse()
        return Evidence(Split(security_id=sid, ratio=ratio), identifier, None)
    if (kind != "cash_dividends" or row.get("ex_date") != session.isoformat()
            or row.get("cusip") != listing.cusip or row.get("due_bill_redemption_date")
            or row.get("foreign") is not False or row.get("special") is not False
            or row.get("currency") not in (None, "USD") or row.get("sub_type")
            or row.get("due_bill_on_date") or row.get("due_bill_off_date")):
        raise refuse()
    payable = session_input(row.get("payable_date"))
    rate = row.get("rate")
    if (payable < session or not isinstance(rate, Decimal) or not rate.is_finite() or rate <= 0):
        raise refuse()
    event = Dividend(security_id=sid, source=str(identifier), per_share=rate)
    return Evidence(event, identifier, payable)


def _merger(kind, row, session, listing, identifier, review):
    if (not review or not review.reference.strip() or review.effective != session
            or row.get("effective_date") != session.isoformat()
            or row.get("acquiree_cusip") != listing.cusip or row.get("currency") not in (None, "USD")):
        raise refuse()
    target = review.successor
    if isinstance(review.terms, CashDeal):
        if (kind != "cash_mergers" or target is not None or not isinstance(row.get("rate"), Decimal)
                or row["rate"] != review.terms.cash_per_share):
            raise refuse()
    else:
        cash = review.terms.cash_per_share
        if (kind != ("stock_and_cash_mergers" if cash else "stock_mergers")
                or row.get("cash_rate") != cash or (cash and not isinstance(row["cash_rate"], Decimal))
                or target is None or target.session != session or target.issuer_id != review.terms.issuer_id
                or row.get("acquirer_symbol") != target.ticker or row.get("acquirer_cusip") != target.cusip
                or _ratio(row.get("acquirer_rate"), row.get("acquiree_rate")) != review.terms.ratio):
            raise refuse()
    payable = session_input(row["payable_date"]) if row.get("payable_date") is not None else session
    if payable < session:
        raise refuse()
    digest = fingerprint(kind, row) if isinstance(review.terms, Conversion) else None
    return Evidence(review.terms, identifier, payable, digest)
