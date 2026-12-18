"""Prepare one reviewed parent/child pair for offline research. No book changes."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
from math import isfinite
import re
from typing import Literal
from urllib.parse import urlsplit

from stocker_batch import alpaca_paper, postgres, rc1_actions, rc1_evidence, rc1_history, rc1_prices
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import Contract, PlanningRefused, Positive, Session, SHADOW_SALE_FACTOR, closing_calendar
from stocker_batch.rc1_formation_inputs import now
from stocker_batch.v3_distributions import Spin
from stocker_batch.v3_entries import Quote
from tools import qualify_cash_buyer as buyer
from tools.reviewed_scope import reviewed_index


class _Review(Contract):
    study: str
    fingerprint: str
    day: Session
    record_date: Session
    ratio: Positive
    issuer_url: str
    statement: str
    entitlement: Literal["unconditional-prior-close"]
    residual: Literal["research-net-open-0.999"]
    source_lookup: dict
    new_lookup: dict
    child_prices: dict[str, str]


@dataclass(frozen=True)
class Plan:
    day: date
    parent: str
    fingerprints: tuple[str, ...]
    spins: tuple[Spin, ...]
    quotes: tuple[tuple[str, Quote], ...]


def _invalid():
    return PlanningRefused("RC1_SPIN_UNPROVEN", "Verify the spin-off terms, identities and traded prices")


def _terms(capture, index, review):
    row, = (r for r in capture.groups.get("spin_offs", ())
            if rc1_actions.fingerprint("spin_offs", r) == review.fingerprint)
    day = review.day
    if (row.keys() != {"id", "source_symbol", "source_cusip", "new_symbol", "new_cusip",
                       "source_rate", "new_rate", "record_date", "ex_date", "payable_date",
                       "process_date", "due_bill_redemption_date"}
            or row["source_cusip"] == row["new_cusip"] or review.record_date >= day
            or row["record_date"] != str(review.record_date)
            or any(row[f] != str(day) for f in ("ex_date", "payable_date", "process_date",
                                               "due_bill_redemption_date"))):
        raise _invalid()
    for rate in (row["new_rate"], row["source_rate"]):
        if (not isinstance(rate, Decimal) or not rate.is_finite() or rate <= 0
                or rate.adjusted() >= 24 or rate.as_tuple().exponent < -21):
            raise _invalid()
    if Fraction(row["new_rate"]) != Fraction(review.ratio) * Fraction(row["source_rate"]):
        raise _invalid()
    index.require_complete_roles(day)
    return row


def _identity(root, panel, index, review, stock, row, role, lookup):
    asset, day = stock.asset, review.day
    code = row[role + "_cusip"]
    answer = lookup["response"]
    stamp = datetime.fromisoformat(lookup["received"])
    if (lookup.keys() != {"schema", "origin", "path", "study", "received", "response"}
            or lookup["schema"] != "asset-link-1" or lookup["study"] != review.study
            or lookup["origin"] != alpaca_paper.PAPER_ORIGIN or lookup["path"] != "/v2/assets/" + code
            or stamp.tzinfo != timezone.utc or not closing_calendar(day).session_close(day) <= stamp <= now()
            or not asset.asset_id.int or asset.exchange not in rc1_evidence.VENUES
            or asset.ticker != row[role + "_symbol"] or not rc1_evidence.matches(answer, asset, code)
            or "error" in answer or "errors" in answer):
        raise _invalid()
    buyer._original(root, panel.days[-1], asset, code)
    matches = index.related(day, asset.ticker, code)
    cuts = [b for b in panel.boundaries.get(asset.ticker, ()) if b.session == day]
    key = (day, str(asset.asset_id))
    if (len(matches) != 1 or matches[0].fingerprint != review.fingerprint
            or cuts != [rc1_history.Boundary(day, identity=review.fingerprint)]
            or (role == "source" and panel.continuing.get(key) != review.fingerprint)
            or (role == "new" and key in panel.continuing) or panel.events.get(key)):
        raise _invalid()


def _bar(stock, day, end):
    bar = stock.bars[end]
    if (not bar or bar.session != day or not all(
            x and x > 0 and isfinite(x) for x in (bar.volume, bar.raw_close, bar.signal_close))):
        raise _invalid()
    return bar


def _quote(stock, day, bar):
    raw, signal = stock.opens[day]
    rc1_prices.check_opening(raw, signal, bar)
    return Quote(raw_open=raw, signal_open=signal)


def prepare(panel, capture, review, *, seal, approval, index, child, root):
    """Require a reproduced panel, independently resolved full index and verified child SIP slice."""
    try:
        if (sha256(postgres.canonical_json(review)).hexdigest() != approval
                or (capture.start, capture.end) != action_window(panel.days[0], panel.days[-1])):
            raise _invalid()
        terms = _Review.model_validate(review)
        url = urlsplit(terms.issuer_url)
        day = terms.day
        if (terms.study != seal or not re.fullmatch("[0-9a-f]{64}", seal)
                or url.scheme != "https" or not url.hostname or url.username or not terms.statement.strip()
                or day not in panel.days[300:] or not closing_calendar(day).is_session(day)):
            raise _invalid()
        index = reviewed_index(capture, index)
        row = _terms(capture, index, terms)
        parent, = (k for k, s in panel.stocks.items() if s.asset.ticker == row["source_symbol"])
        stock = panel.stocks[parent]
        key = str(child.asset.asset_id)
        end = panel.days.index(day)
        prior = panel.days[end - 1]
        if (parent != str(stock.asset.asset_id) or stock.first > prior
                or prior != closing_calendar(day).previous_session(day).date()
                or len(stock.bars) != len(panel.days) or len(child.bars) != len(panel.days)
                or key in panel.stocks or any(s.asset.ticker == child.asset.ticker for s in panel.stocks.values())
                or child.first != day or child.opens.keys() != {day}
                or any(b is not None for i, b in enumerate(child.bars) if i != end)):
            raise _invalid()
        _identity(root, panel, index, terms, stock, row, "source", terms.source_lookup)
        _identity(root, panel, index, terms, child, row, "new", terms.new_lookup)
        before, today = _bar(stock, prior, end - 1), _bar(stock, day, end)
        _quote(stock, day, today)
        change = (today.signal_close / float(today.raw_close)) / (before.signal_close / float(before.raw_close))
        if not isfinite(change) or abs(change - 1) > rc1_history.TOLERANCE:
            raise _invalid()
        bar = _bar(child, day, end)
        quote = _quote(child, day, bar)
        if terms.child_prices != dict(raw_open=str(quote.raw_open), signal_open=str(quote.signal_open),
                                      raw_close=str(bar.raw_close), signal_close=str(bar.signal_close),
                                      volume=str(bar.volume)):
            raise _invalid()
        with localcontext() as ctx:
            ctx.prec = 64
            spin = Spin(security_id=parent, child=key, ratio=terms.ratio,
                        residual_price=quote.raw_open * SHADOW_SALE_FACTOR)
        return Plan(day, parent, (terms.fingerprint,), (spin,), ((key, quote),))
    except PlanningRefused:
        raise
    except (ArithmeticError, AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise _invalid() from None
