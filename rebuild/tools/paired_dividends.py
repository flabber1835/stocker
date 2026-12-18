"""Preserve separate payment identities for historical comparisons and replay."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from math import isfinite
from uuid import UUID

from stocker_batch import rc1_formation
from stocker_batch import rc1_formation_dividends as dividends
from stocker_batch.planning import PlanningRefused, session_input
from stocker_batch.v3_actions import Dividend
from stocker_batch.v3_entries import Holding
from tools import review_dividends


def _invalid():
    return PlanningRefused("PAIRED_DIVIDEND_MISMATCH", "Check the complete dated payment group")


@dataclass(frozen=True)
class Payment:
    source: str
    payable: date
    rate: Decimal


@dataclass(frozen=True)
class Projection:
    security_id: str
    session: date
    payments: tuple[Payment, ...]

    def bar_rate(self) -> float:
        # Reference bars have one binary64 field. Round once, only at this boundary.
        total = sum(Fraction(p.rate) for p in self.payments)
        try:
            rate = float(total)
        except OverflowError:
            raise _invalid() from None
        if not isfinite(rate) or rate <= 0:
            raise _invalid()
        return rate

    def expected_claims(self, prior: tuple[Holding, ...]) -> dict[str, Fraction]:
        """Independent pre-open oracle. No ex-day purchases or account postings."""
        if len({lot.slot for lot in prior}) != len(prior):
            raise _invalid()
        shares = sum(Fraction(lot.shares) for lot in prior if lot.security_id == self.security_id)
        return {p.source: shares * Fraction(p.rate) for p in self.payments} if shares else {}


def distinct(panel: rc1_formation.Panel, session: date, key: str) -> None:
    """A new ID and more decimal places need not imply another payment."""
    records = panel.events.get((session, key), ())
    if len(records) < 2 or not any(kind == "cash_dividends" for kind, _, _ in records):
        return
    ticker = panel.stocks[key].asset.ticker
    intervals = []
    for record in records:
        # Reuse the native group bounds before raising ten to any power.
        dividends._component(record, ticker, session, key, grouped=True)
        row = record[1]
        rate = row["rate"]
        half = Fraction(1, 2 * 10 ** max(0, -rate.as_tuple().exponent))
        amount = Fraction(rate)
        intervals.append((row["payable_date"], amount - half, amount + half))
    intervals.sort()
    for (day, _, high), (other, low, _) in zip(intervals, intervals[1:]):
        if day == other and low <= high:
            raise PlanningRefused("DIVIDEND_IDENTITY_AMBIGUOUS", "Verify separate payment identities")


def project(panel: rc1_formation.Panel, session: date, key: str, *, histories=None) -> Projection:
    """The reference rate requires the same independent terms as a reviewed opening."""
    distinct(panel, session, key)
    review_dividends.require(panel, session, key, histories)
    return _components(panel, session, key)


def _components(panel: rc1_formation.Panel, session: date, key: str) -> Projection:
    """Structural inventory only. No reviewed payment authorization."""
    events = rc1_formation._actions(panel, session, key)
    records = panel.events.get((session, key), ())
    stock = panel.stocks[key]
    if (not records or len(events) != len(records) or str(stock.asset.asset_id) != key
            or session not in panel.days or session < stock.first):
        raise _invalid()
    payments = {}
    terms = set()
    for kind, row, matched in records:
        source, rate = row.get("id"), row.get("rate")
        try:
            identifier = UUID(str(source))
            payable = session_input(row.get("payable_date"))
        except (ValueError, TypeError):
            raise _invalid() from None
        if (kind != "cash_dividends" or matched is not True or not identifier.int
                or source != str(identifier) or source in payments
                or row.get("symbol") != stock.asset.ticker or row.get("ex_date") != str(session)
                or row.get("effective_date", str(session)) != str(session) or payable < session
                or not isinstance(rate, Decimal) or not rate.is_finite() or rate <= 0
                or (rate, payable) in terms):
            raise _invalid()
        payments[source] = Payment(source, payable, rate)
        terms.add((rate, payable))

    remaining = set(payments)
    for event in events:
        if (not isinstance(event, Dividend) or event.security_id != key
                or event.source not in remaining or event.per_share != payments[event.source].rate):
            raise _invalid()
        remaining.remove(event.source)
    return Projection(key, session, tuple(payments[k] for k in sorted(payments)))
