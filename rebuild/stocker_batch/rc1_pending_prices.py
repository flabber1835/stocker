"""Preserve and reconstruct the two-session basis for each new unpriced right."""

from decimal import Decimal
from typing import Annotated

from pydantic import Field

from . import rc1_actions, rc1_event_parser, rc1_formation_dividends as dividends, v3_pending
from .planning import Contract, Session, closing_calendar


# Serialize the original decimals. The rounding bounds depend on their trailing zeros.
Value = Annotated[Decimal, Field(gt=0, allow_inf_nan=False, max_digits=45, decimal_places=21)]


class Bar(Contract):
    o: Value
    h: Value
    l: Value
    c: Value
    v: Value

    @classmethod
    def capture(cls, row):
        if not isinstance(row, dict) or not all(isinstance(row.get(k), Decimal) for k in "ohlcv"):
            raise v3_pending.invalid()
        try:
            return cls(**{k: row[k] for k in "ohlcv"})
        except ValueError:
            raise v3_pending.invalid() from None


class Observation(Contract):
    session: Session
    raw: Bar
    adjusted: Bar


Pair = tuple[Observation, Observation]


def scale(prices, ticker, day, raw, adjusted, *, invalid=v3_pending.invalid):
    quote = prices.equities.get(ticker)
    if (not quote or not quote.raw_open or not quote.bars or not quote.bars[-1]
            or quote.bars[-1].session != day or quote.raw_open != quote.signal_open
            or float(quote.bars[-1].raw_close) != quote.bars[-1].signal_close):
        raise invalid()
    return dividends._scale(raw, adjusted, quote.bars[-1], (quote.raw_open, quote.signal_open), daily_review=True)


def capture(ticker, days, raw, adjusted) -> Pair:
    return tuple(Observation(session=str(day), raw=Bar.capture(raw.get(ticker, {}).get(day)),
                             adjusted=Bar.capture(adjusted.get(ticker, {}).get(day))) for day in days)


def notice(sid, listing, rows, pair: Pair, before, after):
    day = listing.session
    previous = closing_calendar(day).previous_session(day).date()
    if (before.sessions != (previous,) or after.sessions != (day,)
            or (pair[0].session, pair[1].session) != (previous, day)):
        raise v3_pending.invalid()
    scales, proof = [], []
    for item, prices in zip(pair, (before, after), strict=True):
        raw, adjusted = item.raw.model_dump(), item.adjusted.model_dump()
        scales.append(scale(prices, listing.ticker, item.session, raw, adjusted))
        proof.append([listing.ticker, str(item.session), raw, adjusted])
    records = tuple(("cash_dividends", row, True) for row in rows)
    group = rc1_event_parser.parse(sid, day, listing, records)
    return group.notice(pair[0].raw.c, *scales, rc1_actions.fingerprint("sip", proof))


def verify(review, before, after, previous, today):
    """Replay the original scope using the sealed capture as a local provider."""
    from . import rc1_auto_review as auto

    day = review.session
    if today.session != day or previous.session != closing_calendar(day).previous_session(day).date():
        raise v3_pending.invalid()
    for sid, item in review.listings.items():
        auto._approval(sid, item.asset_id, item.ticker, previous, today)
    groups = auto._pending(day, review.listings, today, after[1])
    ordinary = auto._actions(after[1], day, review.listings, before[1], after[1], pending=groups)
    if review.unresolved or ordinary != review.ordinary or groups.keys() != review.pending_prices.keys():
        raise v3_pending.invalid()
    # Decimal equality alone would ignore a change in the provider's reported precision.
    expected = (notice(sid, review.listings[sid], groups[sid], review.pending_prices[sid], before[0], after[0])
                for sid in sorted(groups))
    if tuple(item.digest() for item in expected) != tuple(item.digest() for item in review.pending):
        raise v3_pending.invalid()
