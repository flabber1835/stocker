"""Interpret one effective opening group after the caller establishes its scope."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from . import figi, v3_pending
from .alpaca_paper import parse_nonzero_uuid
from .planning import PlanningRefused, session_input
from .rc1_event_terms import MERGERS, Evidence, Listing, _merger, _terms, refuse

if TYPE_CHECKING:
    from .v3_feed import ReviewedDeal, SplitChange


CASH = "cash_dividends"
SPLITS = {"forward_splits", "reverse_splits"}


def depositary(decision: figi.Decision | None) -> bool:
    if (not decision or decision.status != "eligible" or decision.kind not in figi.TYPES
            or figi.TYPES[decision.kind] != decision.broad):
        raise PlanningRefused("DIVIDEND_CLASS_UNPROVEN", "Verify the dated listing classification")
    return decision.broad == "Depositary Receipt"


def _separate(rows):
    if len(rows) > 1 and not v3_pending.distinct(
            (session_input(row["payable_date"]), row["rate"]) for row in rows):
        raise PlanningRefused("DIVIDEND_IDENTITY_AMBIGUOUS", "Verify separate payment identities")


def distinct(records, ticker, session, sid):
    """Strict comparison readers validate every component before checking precision."""
    from .rc1_formation_dividends import _component

    if len(records) > 1 and any(kind == CASH for kind, _, _ in records):
        for record in records:
            _component(record, ticker, session, sid, grouped=True)
        _separate([row for _, row, _ in records])


@dataclass(frozen=True)
class Group:
    sid: str
    session: date
    listing: Listing
    kind: str
    rows: tuple[dict, ...]
    change: "SplitChange | None"
    deal: "ReviewedDeal | None"

    def pending(self, decision: figi.Decision) -> bool:
        """Whether this cash group needs independent depositary evidence for valuation."""
        if self.kind != CASH or not depositary(decision):
            return False
        if any(r["special"] for r in self.rows) or not any(r["foreign"] for r in self.rows):
            raise refuse()
        return True

    def distinct(self):
        if self.kind == CASH:
            _separate(self.rows)

    def notice(self, previous_close, prior_scale, ex_scale, price_digest):
        if self.kind != CASH:
            raise refuse()
        return v3_pending.notice(self.sid, self.listing.asset_id, self.listing.cusip, self.listing.ticker,
                                 self.session, self.rows, previous_close, prior_scale, ex_scale, price_digest)

    def evidence(self) -> tuple[Evidence, ...]:
        """Only directly supported payments, splits or separately reviewed deals."""
        try:
            self.distinct()
            if self.kind in MERGERS:
                row, = self.rows
                return (_merger(self.kind, row, self.session, self.listing, UUID(row["id"]), self.deal),)
            return tuple(_terms(self.sid, self.kind, row, self.session, self.listing, UUID(row["id"]), self.change)
                         for row in self.rows)
        except PlanningRefused:
            raise
        except (KeyError, AttributeError, TypeError, ValueError, ArithmeticError):
            raise refuse() from None


def _payment(row, session):
    payable = session_input(row.get("payable_date"))
    rate = row.get("rate")
    if (not isinstance(rate, Decimal) or not rate.is_finite() or rate <= 0
            or type(row.get("special")) is not bool or type(row.get("foreign")) is not bool
            or row.get("currency") not in (None, "USD") or row.get("sub_type")
            or any(row.get(f"due_bill_{term}_date") for term in ("on", "off", "redemption"))
            or row.get("effective_date", str(session)) != str(session) or payable < session
            or row.get("declaration_date") is not None and session_input(row["declaration_date"]) > session
            or row.get("record_date") is not None and not session <= session_input(row["record_date"]) <= payable):
        raise refuse()


def parse(sid: str, session: date, listing: Listing, records, *, change=None, deal=None) -> Group:
    """A triple contains the provider family, original row and verified participant match."""
    try:
        records = tuple(records)
        if not records or not sid.strip() or listing.session != session or not listing.asset_id.int:
            raise refuse()
        kind = records[0][0]
        merger = kind in MERGERS
        if (not merger and kind not in SPLITS and kind != CASH or kind != CASH and len(records) != 1
                or change is not None and (kind != "reverse_splits" or change.security_id != sid
                                           or change.current != listing)
                or merger != (deal is not None) or merger and deal.terms.security_id != sid):
            raise refuse()
        symbol = "acquiree_symbol" if merger else "symbol"
        code = "acquiree_cusip" if merger else "old_cusip" if kind == "reverse_splits" else "cusip"
        expected = change.previous.cusip if change else listing.cusip
        ordered = {}
        for family, row, matched in records:
            identifier = parse_nonzero_uuid(row.get("id"))
            if (family != kind or matched is not True or not identifier or identifier in ordered
                    or row.get("id") != str(identifier) or row.get(symbol) != listing.ticker
                    or row.get(code) != expected
                    or row.get("effective_date" if merger else "ex_date") != str(session)
                    or merger and row.get("ex_date") not in (None, str(session))
                    or kind in SPLITS and row.get("effective_date") not in (None, str(session))):
                raise refuse()
            if kind == CASH:
                _payment(row, session)
            ordered[identifier] = dict(row)
        return Group(sid, session, listing, kind, tuple(ordered[k] for k in sorted(ordered)), change, deal)
    except PlanningRefused:
        raise
    except (KeyError, AttributeError, TypeError, ValueError, IndexError, ArithmeticError):
        raise refuse() from None
