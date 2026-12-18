"""Constrain frozen price histories to a consistent security and price basis."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from math import isfinite

from .planning import PlanningRefused, session_input
from .figi import Identity
from .figi_cache import Catalog
from .ranking_window import Observation
from .rc1_actions import DELIVERY_SCOPE, deliveries, fingerprint
from .rc1_universe import Series, observed_series

TOLERANCE = 0.0005
PARTICIPANTS = {
    "name_changes": ("old_symbol", "new_symbol"),
    "unit_splits": ("old_symbol", "new_symbol"),
    "stock_mergers": ("acquiree_symbol", "acquirer_symbol"),
    "stock_and_cash_mergers": ("acquiree_symbol", "acquirer_symbol"),
    "cash_mergers": ("acquiree_symbol",),
    "spin_offs": ("source_symbol", "new_symbol"),
    "rights_distributions": ("source_symbol", "new_symbol"),
}


@dataclass(frozen=True)
class Boundary:
    session: date
    ratio: float | None = None
    acquisition: str | None = None
    identity: str | None = None


def _invalid():
    return PlanningRefused("RC1_HISTORY_UNRESOLVED", "Review the dated action and price history")


def _boundary(kind: str, row: dict, symbols: set[str]) -> Boundary:
    when = row.get("ex_date") or row.get("effective_date")
    if not when and kind in {"name_changes", "partial_calls", "worthless_removals"}:
        when = row.get("process_date")
    try:
        day = session_input(when)
    except ValueError:
        raise _invalid() from None
    if kind in ("forward_splits", "reverse_splits") and symbols == {row.get("symbol")}:
        try:
            if isinstance(row["old_rate"], bool) or isinstance(row["new_rate"], bool):
                return Boundary(day)
            old, new = float(row["old_rate"]), float(row["new_rate"])
            if 0 < old < float("inf") and 0 < new < float("inf"):
                ratio = new / old
                if (kind == "forward_splits" and 1 < ratio < float("inf")
                        or kind == "reverse_splits" and 0 < ratio < 1):
                    return Boundary(day, ratio)
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
    return Boundary(day)


def _delivery_aliases(groups):
    """Match only an explicit symbol and CUSIP pair from the same role."""
    aliases = defaultdict(dict)
    codes = {code for kind, rows in groups.items() for row in rows if isinstance(row, dict)
             for _, code in deliveries(kind, row) if code}
    if not codes:
        return aliases
    for kind, rows in groups.items():
        for row in rows:
            if not isinstance(row, dict):
                raise _invalid()
            pairs = list(deliveries(kind, row))
            for key, name in row.items():
                if key == "symbol" or key.endswith("_symbol"):
                    pairs.append((name, row.get(key.removesuffix("symbol") + "cusip")))
            if kind == "reverse_splits":
                pairs.append((row.get("symbol"), row.get("old_cusip")))
                if "new_symbol" not in row:
                    pairs.append((row.get("symbol"), row.get("new_cusip")))
            for name, code in pairs:
                if isinstance(name, str) and name and isinstance(code, str) and code in codes:
                    when = _boundary(kind, row, set()).session
                    aliases[code][name] = min(when, aliases[code].get(name, when))
    return aliases


def action_index(groups: dict[str, list[dict]], *, scope=DELIVERY_SCOPE) -> dict[str, tuple[Boundary, ...]]:
    """Index a complete capture, preserving participants on both sides of an event."""
    if scope not in (None, DELIVERY_SCOPE):
        raise _invalid()
    aliases = _delivery_aliases(groups) if scope else {}
    by_symbol = defaultdict(list)
    for kind, rows in groups.items():
        if kind == "cash_dividends":
            continue
        required = PARTICIPANTS.get(kind, ("symbol",))
        for row in rows:
            if not isinstance(row, dict) or not all(row.get(field) for field in required):
                raise _invalid()
            values = [v for k, v in row.items() if (k == "symbol" or k.endswith("_symbol")) and v]
            if not all(isinstance(s, str) and s.strip() == s for s in values):
                raise _invalid()
            symbols = set(values)
            change = replace(_boundary(kind, row, symbols), identity=fingerprint(kind, row))
            if scope:
                for ticker, code in deliveries(kind, row):
                    if ticker:
                        symbols.add(ticker)
                    symbols.update(name for name, first in aliases.get(code, {}).items() if first <= change.session)
            for symbol in symbols:
                event = change
                if (kind in ("stock_mergers", "stock_and_cash_mergers") and row.get("id")
                        and symbol == row["acquirer_symbol"] and symbol != row["acquiree_symbol"]):
                    event = replace(change, acquisition=fingerprint(kind, row))
                if kind == "name_changes" and symbol == row["new_symbol"] and row.get("id"):
                    event = replace(change, acquisition=fingerprint(kind, row))
                by_symbol[symbol].append(event)
    return {key: tuple(sorted(items, key=lambda b: (b.session, b.ratio or 0, b.identity)))
            for key, items in by_symbol.items()}


def screen(series: Series, actions: dict[str, tuple[Boundary, ...]], session: date) -> Series:
    """Keep the original calendar slots. Do not create a price for a missing day."""
    if not series.valid_from <= session <= series.valid_through:
        raise _invalid()
    splits = {}
    through = date.min
    for event in actions.get(series.asset.ticker, ()):
        if not series.valid_from <= event.session <= session:
            continue
        if event.ratio is None:
            through = max(through, event.session)
        elif event.session in splits:
            raise _invalid()
        else:
            splits[event.session] = event.ratio

    prior = None
    for bar in series.bars:
        if bar and bar.session > session:
            raise _invalid()
        if bar is None or bar.signal_close is None or bar.session < series.valid_from:
            prior = None
            continue
        basis = bar.signal_close / float(bar.raw_close)
        if not isfinite(basis) or basis <= 0:
            raise _invalid()
        expected = splits.pop(bar.session, None)
        if prior is None:
            if expected is not None:
                through = max(through, bar.session)
        elif abs(basis / prior / (expected or 1.) - 1.) > TOLERANCE:
            through = max(through, bar.session)
        prior = basis
    if splits:
        through = max(through, max(splits))
    bars = tuple(b if b and b.session >= series.valid_from and b.session > through and b.signal_close else None
                 for b in series.bars)
    first = next((b.session for b in bars if b), session)
    return replace(series, valid_from=first, bars=bars)


def confirm_retained(series: Series, events: tuple[Boundary, ...]) -> None:
    """A newly reported break must not silently alter a previous ranking."""
    seen_splits = set()
    for event in events:
        if not series.valid_from <= event.session <= series.valid_through:
            continue
        if not any(bar and bar.session <= event.session for bar in series.bars):
            continue
        if event.ratio is not None:
            if event.session in seen_splits:
                raise _invalid()
            seen_splits.add(event.session)
            index = next((i for i, bar in enumerate(series.bars) if bar and bar.session == event.session), None)
            if index and series.bars[index - 1]:
                pair = series.bars[index - 1:index + 1]
                window = Series(series.asset, pair[0].session, event.session, pair)
                if screen(window, {series.asset.ticker: (event,)}, event.session).bars[-1]:
                    continue
        raise PlanningRefused("RC1_PRIOR_ACTION_CONFLICT", "Review the earlier price history before advancing")


def observed_panel(catalog: Catalog, prices: dict[Identity, tuple[Observation | None, ...]],
                   groups: dict[str, list[dict]]):
    """Build a price panel for the classified universe using our own observation intervals."""
    if catalog.missing:
        raise PlanningRefused("RC1_CATALOG_INCOMPLETE", "Finish the dated inventory first")
    actions = action_index(groups)
    result = {}
    for key, entry in catalog.entries.items():
        if entry.decision.status != "eligible":
            continue
        if entry.asset not in prices:
            raise _invalid()
        bounded = observed_series(catalog, entry.asset, prices[entry.asset])
        result[key] = screen(bounded, actions, catalog.session)
    return result
