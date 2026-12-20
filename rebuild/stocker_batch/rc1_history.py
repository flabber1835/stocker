"""Constrain frozen price histories to a consistent security and price basis."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from math import isfinite
from uuid import UUID

from .alpaca_paper import parse_nonzero_uuid
from .planning import PlanningRefused, session_input
from .figi import Identity
from .figi_cache import Catalog
from .ranking_window import Observation
from .rc1_actions import DELIVERY_SCOPE, PREVIOUS_SCOPE, check_families, deliveries, extra_split_party, fingerprint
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
    provider_id: UUID | None = None
    identity_change: bool = False


def _invalid():
    return PlanningRefused("RC1_HISTORY_UNRESOLVED", "Review the dated action and price history")


def split_identity_conflict(row, *, new_code=None):
    code = row.get("old_cusip", row.get("cusip"))
    return (row.get("new_symbol", row["symbol"]) != row["symbol"]
            or extra_split_party(row)
            or bool(row.get("stock_movements")) or row.get("new_cusip", code) != (new_code or code)
            or row.get("cusip", code) != code)


def split_ratio(row) -> Decimal | None:
    """Divide provider decimals before converting the quotient to a historical price factor."""
    try:
        old, new = Decimal(str(row["old_rate"])), Decimal(str(row["new_rate"]))
        if old.is_finite() and new.is_finite() and min(old, new) > 0:
            ratio = new / old
            if 0 < float(ratio) < float("inf"):
                return ratio
    except (ArithmeticError, KeyError):
        pass
    return None


def _boundary(kind: str, row: dict, symbols: set[str]) -> Boundary:
    when = row.get("ex_date") or row.get("effective_date")
    if not when and kind in {"name_changes", "partial_calls", "worthless_removals"}:
        when = row.get("process_date")
    try:
        day = session_input(when)
    except ValueError:
        raise _invalid() from None
    if kind in ("forward_splits", "reverse_splits") and symbols == {row.get("symbol")}:
        ratio = float(split_ratio(row) or 0)
        if kind == "forward_splits" and ratio > 1 or kind == "reverse_splits" and 0 < ratio < 1:
            return Boundary(day, ratio, provider_id=parse_nonzero_uuid(row.get("id")),
                            identity_change=split_identity_conflict(row))
    return Boundary(day)


def _hints(kind, row, scope):
    """Include an unnamed buyer or alternate as a conflict hint only."""
    moves = deliveries(kind, row)
    if scope == DELIVERY_SCOPE and kind in ("cash_mergers", "unit_splits"):
        role = "acquirer" if kind == "cash_mergers" else "alternate"
        code = row.get(role + "_cusip")
        if not row.get(role + "_symbol") and code is not None and code != "":
            if not isinstance(code, str) or code.strip() != code:
                raise _invalid()
            return (*moves, (None, code))
    return moves


def _delivery_aliases(groups, scope):
    """Match only an explicit symbol and CUSIP pair from the same role."""
    aliases = defaultdict(dict)
    codes = {code for kind, rows in groups.items() for row in rows if isinstance(row, dict)
             for _, code in _hints(kind, row, scope) if code}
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
    if scope not in (None, PREVIOUS_SCOPE, DELIVERY_SCOPE):
        raise _invalid()
    if scope == DELIVERY_SCOPE:
        check_families(groups)
    aliases = _delivery_aliases(groups, scope) if scope else {}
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
                for ticker, code in _hints(kind, row, scope):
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
    # A dividend alone preserves price history. On a split date it rules out a standalone adjustment.
    for row in groups.get("cash_dividends", ()):
        if not isinstance(row, dict):
            raise _invalid()
        events = by_symbol.get(row.get("symbol"))
        if events and any(event.ratio and str(event.session) == row.get("ex_date") for event in events):
            events.append(Boundary(session_input(row["ex_date"]), identity=fingerprint("cash_dividends", row)))
    return {key: tuple(sorted(items, key=lambda b: (b.session, b.ratio or 0, b.identity)))
            for key, items in by_symbol.items()}


def screen(series: Series, actions: dict[str, tuple[Boundary, ...]], session: date, *, reviewed_split=None) -> Series:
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
            if event.identity_change and (not reviewed_split or reviewed_split != event.identity):
                through = max(through, event.session)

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
    applied = applied_splits(actions, series.asset.ticker, first, session)
    return replace(series, valid_from=first, bars=bars, applied_splits=applied)


def applied_splits(actions, ticker, first, session):
    """Only split pairs inside the surviving history can have applied."""
    return tuple((event.session, event.provider_id, ticker, event.identity)
                 for event in actions.get(ticker, ())
                 if event.provider_id and event.ratio and first < event.session <= session)


def verify_split_versions(previous: dict[UUID, Series], groups: dict) -> None:
    """A revised symbol, family or date may bypass a per-symbol historical screen."""
    known = {}
    dates = {}
    for series in previous.values():
        for day, identifier, ticker, digest in series.applied_splits:
            known[identifier] = digest
            dates[ticker, str(day)] = digest
    if not known:
        return
    for kind, rows in groups.items():
        for row in rows:
            expected = known.get(parse_nonzero_uuid(row.get("id")))
            if kind in ("forward_splits", "reverse_splits", "cash_dividends"):
                expected = expected or dates.get((row.get("symbol"), row.get("ex_date")))
            # Earlier panels could retain a split without noticing an identifier-only party.
            if expected and (expected != fingerprint(kind, row) or extra_split_party(row)):
                raise PlanningRefused("RC1_ACTION_VERSION_CONFLICT", "Review the earlier price history and split terms")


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
                record = (event.session, event.provider_id, series.asset.ticker, event.identity)
                proof = event.identity if record in series.applied_splits else None
                if screen(window, {series.asset.ticker: (event,)}, event.session, reviewed_split=proof).bars[-1]:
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
