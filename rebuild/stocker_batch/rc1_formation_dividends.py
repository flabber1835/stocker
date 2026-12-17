"""Gross foreign and special cash evidence for retrospective formation only."""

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


def capture(root, days, close, stocks, events, source, *, domestic_special=False):
    receipt = root / ("special-proof" if domestic_special else "dividend-proof")
    if domestic_special and source is None and not receipt.exists():
        # Older sealed runs have no domestic evidence. Review still requires prices.
        return {}
    wanted = defaultdict(list)
    for (ex, key), records in events.items():
        for kind, row, matched in records:
            wanted_flag = (row.get("foreign") is False and row.get("special") is True
                           if domestic_special else row.get("foreign") is True)
            if kind == "cash_dividends" and matched and wanted_flag:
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
        inputs.freeze(receipt, market.reader.digest.hexdigest().encode(), source is not None)
    return result


def invalid():
    return PlanningRefused("RC1_FOREIGN_DIVIDEND_UNPROVEN", "Check dividend terms and both price series")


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
    if len(records) != 1:
        raise invalid()
    kind, row, matched = records[0]
    foreign, special = row.get("foreign"), row.get("special")
    if type(foreign) is not bool or type(special) is not bool or not (foreign or special):
        raise invalid()
    evidence = panel.foreign if foreign else panel.domestic_special
    prices = evidence.get((session, key))
    stock = panel.stocks[key]
    ticker = stock.asset.ticker
    if (not prices or prices.ticker != ticker or str(stock.asset.asset_id) != key
            or session not in panel.days[300:] or stock.first >= session
            or any(event.session == session for event in panel.boundaries.get(ticker, ()))):
        raise invalid()
    identifier = parse_nonzero_uuid(row.get("id"))
    rate = row.get("rate")
    if (kind != "cash_dividends" or matched is not True or not identifier
            or row.get("symbol") != ticker or not rc1_evidence.valid_cusip(row.get("cusip"))
            or (special and row.get("record_date") != str(session))
            or row.get("effective_date", str(session)) != str(session)
            or row.get("currency") not in (None, "USD") or row.get("sub_type")
            or any(row.get(f"due_bill_{term}_date") for term in ("on", "off", "redemption"))
            or row.get("ex_date") != str(session) or not _positive(rate)):
        raise invalid()
    try:
        payable = session_input(row.get("payable_date"))
        if special and row.get("declaration_date") is not None:
            if session_input(row["declaration_date"]) > session:
                raise invalid()
    except ValueError:
        raise invalid() from None
    if payable < session:
        raise invalid()

    index = panel.days.index(session)
    before = panel.days[index - 1]

    def scale(day, i):
        return _scale(prices.raw.get(day), prices.adjusted.get(day), stock.bars[i], stock.opens.get(day))

    prior, current = scale(before, index - 1), scale(session, index)
    confirm_gross(prices.raw[before]["c"], rate, prior, current)
    return Dividend(security_id=key, source=str(identifier), per_share=rate)


def confirm_gross(previous_close, rate, prior_scale, ex_scale):
    lo, hi = prior_scale
    after_lo, after_hi = ex_scale
    # Later dividend adjustments cancel across the two adjacent sessions.
    close = Fraction(previous_close)
    lower = close * (1 - hi / after_lo)
    upper = close * (1 - lo / after_hi)
    gross = Fraction(rate)
    cent = Fraction(1, 100)
    if not (0 < lower < gross < upper < close and gross - cent < lower and upper < gross + cent):
        raise invalid()
