"""Gross foreign cash evidence for retrospective RC1 formation only."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from itertools import batched

from . import rc1_evidence, rc1_formation_inputs as inputs
from .alpaca_paper import parse_nonzero_uuid
from .planning import PlanningRefused, session_input
from .v3_actions import Dividend


@dataclass(frozen=True)
class Prices:
    ticker: str
    raw: dict
    adjusted: dict


def capture(root, days, close, stocks, events, source):
    wanted = defaultdict(list)
    for (ex, key), records in events.items():
        for kind, row, matched in records:
            if kind == "cash_dividends" and matched and row.get("foreign") is True:
                wanted[stocks[key].asset.ticker].append((ex, key))
    market = inputs.Bars(root, days[-1], source)
    result = {}
    for names in batched(sorted(wanted), 40):
        raw = market.historical_rows(set(names), days[299:], "raw", close)
        adjusted = market.historical_rows(set(names), days[299:], "dividend", close)
        for ticker in names:
            for ex, key in wanted[ticker]:
                if ex not in days[300:]:
                    raise invalid()
                pair = (days[days.index(ex) - 1], ex)
                result[ex, key] = Prices(ticker, {d: raw[ticker].get(d) for d in pair},
                                         {d: adjusted[ticker].get(d) for d in pair})
    if wanted:
        inputs.freeze(root / "dividend-proof", market.reader.digest.hexdigest().encode(), source is not None)
    return result


def invalid():
    return PlanningRefused("RC1_FOREIGN_DIVIDEND_UNPROVEN", "Check foreign cash terms and both price series")


def _positive(amount):
    return isinstance(amount, Decimal) and amount.is_finite() and amount > 0


def _scale(raw, adjusted, bar, opening):
    for row in (raw, adjusted):
        if (not row or not all(_positive(row.get(field)) for field in "ohlcv")
                or not row["l"] <= min(row["o"], row["c"]) <= max(row["o"], row["c"]) <= row["h"]):
            raise invalid()
    if (not bar or raw["v"] != adjusted["v"] or float(raw["v"]) != bar.volume
            or raw["c"] != bar.raw_close or (opening and raw["o"] != opening[0])):
        raise invalid()
    lows, highs = [], []
    for field in "ohlc":
        price = adjusted[field]
        half = Fraction(1, 2 * 10 ** max(2, -price.as_tuple().exponent))
        lows.append((Fraction(price) - half) / Fraction(raw[field]))
        highs.append((Fraction(price) + half) / Fraction(raw[field]))
    if max(lows) <= 0 or max(lows) >= min(highs):
        raise invalid()
    return max(lows), min(highs)


def review(panel, session, key):
    records = panel.events.get((session, key), ())
    prices = panel.foreign.get((session, key))
    stock = panel.stocks[key]
    ticker = stock.asset.ticker
    if (len(records) != 1 or not prices or prices.ticker != ticker or str(stock.asset.asset_id) != key
            or session not in panel.days[300:] or stock.first >= session
            or any(event.session == session for event in panel.boundaries.get(ticker, ()))):
        raise invalid()
    kind, row, matched = records[0]
    identifier = parse_nonzero_uuid(row.get("id"))
    rate = row.get("rate")
    if (kind != "cash_dividends" or matched is not True or not identifier
            or row.get("symbol") != ticker or not rc1_evidence.valid_cusip(row.get("cusip"))
            or row.get("foreign") is not True or row.get("special") is not False
            or row.get("currency") not in (None, "USD") or row.get("sub_type")
            or any(row.get(f"due_bill_{term}_date") for term in ("on", "off", "redemption"))
            or row.get("ex_date") != str(session) or not _positive(rate)):
        raise invalid()
    try:
        payable = session_input(row.get("payable_date"))
    except ValueError:
        raise invalid() from None
    if payable < session:
        raise invalid()

    index = panel.days.index(session)
    before = panel.days[index - 1]

    def scale(day, i):
        return _scale(prices.raw.get(day), prices.adjusted.get(day), stock.bars[i], stock.opens.get(day))

    lo, hi = scale(before, index - 1)
    after_lo, after_hi = scale(session, index)
    # Later dividend adjustments cancel across the two adjacent sessions.
    close = Fraction(prices.raw[before]["c"])
    lower = close * (1 - hi / after_lo)
    upper = close * (1 - lo / after_hi)
    gross = Fraction(rate)
    cent = Fraction(1, 100)
    if not (0 < lower < gross < upper < close and gross - cent < lower and upper < gross + cent):
        raise invalid()
    return Dividend(security_id=key, source=str(identifier), per_share=rate)
