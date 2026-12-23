"""Gross foreign, special and grouped cash evidence for retrospective formation only."""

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


def _start(index, grouped):
    return max(299, index - (5 if grouped else 1))


def capture(root, days, close, stocks, events, source, *, domestic_special=False, ordinary_groups=False):
    if ordinary_groups and domestic_special:
        raise invalid()
    name = "special-proof" if domestic_special else "dividend-proof"
    receipt = root / ("group-proof" if ordinary_groups else name)
    if (domestic_special or ordinary_groups) and source is None and not receipt.exists():
        # Older sealed runs may have no domestic evidence. Review still requires prices.
        return {}
    wanted = defaultdict(list)
    for (ex, key), records in events.items():
        if ordinary_groups:
            if len(records) > 1 and all(
                kind == "cash_dividends" and matched is True
                and row.get("foreign") is False and row.get("special") is False
                for kind, row, matched in records
            ):
                wanted[stocks[key].asset.ticker].append((ex, key))
            continue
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
                index = days.index(ex)
                window = days[_start(index, len(events[ex, key]) > 1):index + 1]
                result[ex, key] = Prices(ticker, {d: raw[ticker].get(d) for d in window},
                                         {d: adjusted[ticker].get(d) for d in window})
    if wanted:
        inputs.freeze(receipt, market.reader.digest.hexdigest().encode(), source is not None)
    return result


def invalid():
    return PlanningRefused("RC1_FOREIGN_DIVIDEND_UNPROVEN", "Check dividend terms and both price series")


def _positive(amount):
    return isinstance(amount, Decimal) and amount.is_finite() and amount > 0


def _review_volume(sealed: float | None, observed: Decimal) -> bool:
    """A later SIP observation can include more trades. Keep the sealed ranking input."""
    if sealed is None or not sealed > 0:
        return False
    if observed == Decimal(str(sealed)):
        return True
    # Only accept growth in the range where a stored float can distinguish adjacent shares.
    return sealed.is_integer() and sealed < observed < 2**53 and observed == observed.to_integral_value()


def _scale(raw, adjusted, bar, opening, *, daily_review=False):
    for row in (raw, adjusted):
        if (not isinstance(row, dict) or not all(_positive(row.get(field)) for field in "ohlcv")
                or not row["l"] <= min(row["o"], row["c"]) <= max(row["o"], row["c"]) <= row["h"]):
            raise invalid()
    if (not bar or raw["v"] != adjusted["v"]
            or raw["c"] != bar.raw_close or (opening and raw["o"] != opening[0])):
        raise invalid()
    if daily_review:
        if not _review_volume(bar.volume, raw["v"]):
            raise invalid()
    elif float(raw["v"]) != bar.volume:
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


def _component(record, ticker, session, key, *, grouped):
    kind, row, matched = record
    foreign, special = row.get("foreign"), row.get("special")
    if type(foreign) is not bool or type(special) is not bool or not (grouped or foreign or special):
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
    if grouped and (rate.adjusted() >= 24 or rate.as_tuple().exponent < -21):
        raise invalid()
    try:
        payable = session_input(row.get("payable_date"))
        if (special or grouped) and row.get("declaration_date") is not None:
            if session_input(row["declaration_date"]) > session:
                raise invalid()
        if grouped and row.get("record_date") is not None:
            if not session <= session_input(row["record_date"]) <= payable:
                raise invalid()
    except ValueError:
        raise invalid() from None
    if payable < session:
        raise invalid()
    return Dividend(security_id=key, source=str(identifier), per_share=rate)


def scales(panel, session, key, prices, *, grouped):
    """Validate the original price window and return only the observations actually used."""
    stock = panel.stocks[key]
    ticker = stock.asset.ticker
    if (not prices or prices.ticker != ticker or str(stock.asset.asset_id) != key
            or session not in panel.days[300:] or stock.first >= session
            or any(event.session == session for event in panel.boundaries.get(ticker, ()))):
        raise invalid()
    index = panel.days.index(session)
    before = panel.days[index - 1]
    proof = []

    def scale(day, i):
        raw, adjusted = prices.raw.get(day), prices.adjusted.get(day)
        result = _scale(raw, adjusted, stock.bars[i], stock.opens.get(day))
        proof.append([ticker, str(day), raw, adjusted])
        return result

    prior, current = scale(before, index - 1), scale(session, index)
    if grouped:
        # A payment on day D can change the scale between D-1 and D.
        # Compare prices at or after D only, never across the break.
        boundaries = {event.session for event in panel.boundaries.get(ticker, ())}
        for i in reversed(range(_start(index, True), index - 1)):
            earlier, later = panel.days[i:i + 2]
            if earlier < stock.first or later in boundaries or panel.events.get((later, key)):
                break
            lo, hi = scale(earlier, i)
            prior = max(prior[0], lo), min(prior[1], hi)
            if prior[0] >= prior[1]:
                raise invalid()
    return prices.raw[before]["c"], prior, current, sorted(proof, key=lambda row: row[1])


def _confirm(panel, session, key, prices, rate, minimum=None):
    close, prior, current, _ = scales(panel, session, key, prices, grouped=minimum is not None)
    confirm_gross(close, rate, prior, current, minimum=minimum)


def review(panel, session, key):
    records = panel.events.get((session, key), ())
    if len(records) != 1:
        raise invalid()
    event = _component(records[0], panel.stocks[key].asset.ticker, session, key, grouped=False)
    evidence = panel.foreign if records[0][1]["foreign"] else panel.domestic_special
    _confirm(panel, session, key, evidence.get((session, key)), event.per_share)
    return event


def review_group(panel, session, key):
    """Validate all components before releasing any one of their source-tagged claims."""
    records = panel.events.get((session, key), ())
    if len(records) < 2:
        raise invalid()
    ticker = panel.stocks[key].asset.ticker
    events = [_component(record, ticker, session, key, grouped=True) for record in records]
    terms = {(row["rate"], row["payable_date"]) for _, row, _ in records}
    if (len({event.source for event in events}) != len(records) or len(terms) != len(records)
            or len({row["cusip"] for _, row, _ in records}) != 1):
        raise invalid()

    proofs = []
    if any(row["foreign"] for _, row, _ in records):
        proofs.append(panel.foreign.get((session, key)))
    if any(not row["foreign"] and row["special"] for _, row, _ in records):
        proofs.append(panel.domestic_special.get((session, key)))
    if not proofs:
        proofs.append(panel.grouped.get((session, key)))
    if proofs[0] != proofs[-1]:
        raise invalid()
    amounts = [Fraction(event.per_share) for event in events]
    # Equal Decimal values can have different rounding bounds.
    for prices in proofs:
        _confirm(panel, session, key, prices, sum(amounts), min(amounts))
    return sorted(events, key=lambda event: event.source)


def confirm_gross(previous_close, rate, prior_scale, ex_scale, *, minimum=None):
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
    if minimum is not None and gross - minimum >= lower:
        raise invalid()
