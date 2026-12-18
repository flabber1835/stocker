"""Diagnostic participant index over validated Alpaca captures. No economic effects."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from .alpaca_paper import parse_nonzero_uuid
from .planning import PlanningRefused, session_input
from .rc1_actions import fingerprint


# Economic date, then the provider's participant prefixes. A processing date
# never establishes an economic date. Keep old and new identifiers separate.
_MERGER = ("effective_date", ("acquiree", "acquirer"))
_CATALOG = {
    "capital_gains_distributions": ("ex_date", ("security",)),
    "cash_dividends": ("ex_date", ("security",)),
    "forward_splits": ("ex_date", ("security",)),
    "stock_dividends": ("ex_date", ("security",)),
    "reverse_splits": ("ex_date", ("old", "new")),
    "spin_offs": ("ex_date", ("source", "new")),
    "rights_distributions": ("ex_date", ("source", "new")),
    "unit_splits": ("effective_date", ("old", "new", "alternate")),
    "cash_mergers": _MERGER,
    "stock_mergers": _MERGER,
    "stock_and_cash_mergers": _MERGER,
    "reorganizations": ("effective_date", ("security",)),
    "partial_calls": (None, ("security",)),
    "worthless_removals": (None, ("security",)),
    "name_changes": (None, ("old", "new")),
}


def _invalid():
    return PlanningRefused("RC1_ACTION_SCOPE_UNPROVEN", "Check the action dates and every participant")


@dataclass(frozen=True, slots=True)
class Participant:
    role: str
    symbol: str | None
    cusip: str | None
    isin: str | None = None


@dataclass(frozen=True, slots=True)
class Event:
    kind: str
    identifier: UUID
    fingerprint: str
    process_date: date
    ex_date: date | None
    effective_date: date | None
    payable_date: date | None
    participants: tuple[Participant, ...]
    incomplete: bool

    @property
    def session(self):
        field, _ = _CATALOG[self.kind]
        return getattr(self, field or "effective_date")


def _hint(value):
    if value is not None and (not isinstance(value, str) or not value or value.strip() != value):
        raise _invalid()
    return value


def _participants(kind, row, roles):
    fields = set()
    # These families also label the same security with an optional ISIN.
    # A secondary identifier cannot supply a missing primary participant.
    isin = None
    if kind in {"capital_gains_distributions", "cash_dividends", "worthless_removals"}:
        isin = _hint(row.get("isin"))
        fields.add("isin")
    for role in roles:
        prefix = "" if role == "security" else role + "_"
        symbol = "symbol" if (kind, role) == ("reverse_splits", "old") else prefix + "symbol"
        code = prefix + "cusip"
        fields.update((symbol, code))
        value = row.get(code)
        if kind == "reverse_splits" and role == "new" and value == "":
            value = None
        yield Participant(role, _hint(row.get(symbol)), _hint(value), isin)

    if kind == "reorganizations":
        fields.add("stock_movements")
    if "stock_movements" in fields and row.get("stock_movements") is not None:
        movements = row["stock_movements"]
        if not isinstance(movements, list):
            raise _invalid()
        for move in movements:
            if (not isinstance(move, dict) or move.keys() - {"symbol", "cusip", "new_rate", "source_rate"}
                    or any(isinstance(value, (list, dict)) for value in move.values())):
                raise _invalid()
            name = move.get("symbol")
            yield Participant("delivery", _hint(None if name == "" else name), _hint(move.get("cusip")))

    for key, value in row.items():
        if key not in fields and (isinstance(value, (dict, list)) or any(
                name in key.lower() for name in ("symbol", "cusip", "ticker", "asset_id", "movement", "isin", "figi"))):
            raise _invalid()


def _event(kind, row):
    if not isinstance(row, dict) or not all(isinstance(k, str) for k in row):
        raise _invalid()
    identifier = parse_nonzero_uuid(row.get("id"))
    _, roles = _CATALOG[kind]
    try:
        processed = session_input(row.get("process_date"))
        ex, effective, payable = (session_input(row[k]) if row.get(k) is not None else None
                                  for k in ("ex_date", "effective_date", "payable_date"))
    except ValueError:
        raise _invalid() from None
    if not identifier or (ex and effective and ex != effective):
        raise _invalid()
    incomplete = kind == "reorganizations" and row.get("stock_movements") is None
    participants = []
    for part in _participants(kind, row, roles):
        if part.symbol or part.cusip:
            participants.append(part)
        elif (kind, part.role) in {("cash_mergers", "acquirer"), ("reverse_splits", "new")}:
            incomplete = True
        else:
            raise _invalid()
    return Event(kind, identifier, fingerprint(kind, row), processed, ex, effective, payable,
                 tuple(participants), incomplete)


class Index:
    def __init__(self, events):
        self.events = events
        self._by_hint = defaultdict(list)
        self._aliases = defaultdict(set)
        self._incomplete = {event.session for event in events if event.incomplete}
        for event in events:
            hints = set()
            for part in event.participants:
                symbol, code = ("symbol", part.symbol), ("cusip", part.cusip)
                if part.symbol:
                    hints.add(symbol)
                if part.cusip:
                    hints.add(code)
                if part.symbol and part.cusip:
                    self._aliases[symbol].add(code)
                    self._aliases[code].add(symbol)
                # A US ISIN can reveal another candidate, never establish a match.
                if part.isin and len(part.isin) == 12 and part.isin.startswith("US"):
                    extra = ("cusip", part.isin[2:11])
                    hints.add(extra)
                    for hint in (symbol, code):
                        if hint[1]:
                            self._aliases[hint].add(extra)
                            self._aliases[extra].add(hint)
            for key in hints:
                self._by_hint[key].append(event)
                if event.kind in ("name_changes", "reverse_splits"):
                    self._aliases[key].update(hints)

    def require_complete_roles(self, day: date):
        """Missing parties cannot be ruled out by searching for a known ticker."""
        if type(day) is not date or None in self._incomplete or day in self._incomplete:
            raise _invalid()

    def related(self, day: date, symbol: str, cusip: str, *, aliases=(), codes=()) -> tuple[Event, ...]:
        """Find potential overlaps only. A chain of hints never proves continuity."""
        if type(day) is not date or isinstance(aliases, str) or isinstance(codes, str):
            raise _invalid()
        pending = {("symbol", _hint(v)) for v in (symbol, *aliases)}
        pending.update(("cusip", _hint(v)) for v in (cusip, *codes))
        if any(not value for _, value in pending):
            raise _invalid()
        seen, result = set(), {}
        while pending:
            key = pending.pop()
            seen.add(key)
            pending.update(self._aliases.get(key, set()) - seen)
            for event in self._by_hint.get(key, ()):
                if event.session is None or (event.session == day and event.incomplete):
                    raise _invalid()
                if event.session == day:
                    result[event.identifier] = event
        return tuple(result[key] for key in sorted(result))


def build(groups: dict, *overlapping: dict) -> Index:
    """One event across windows. Reject revisions and in-window duplicates."""
    events = {}
    for capture in (groups, *overlapping):
        if not isinstance(capture, dict) or capture.keys() - _CATALOG.keys():
            raise _invalid()
        seen = set()
        for kind, rows in capture.items():
            if not isinstance(rows, list):
                raise _invalid()
            for row in rows:
                event = _event(kind, row)
                if event.identifier in seen:
                    raise _invalid()
                seen.add(event.identifier)
                if events.setdefault(event.identifier, event) != event:
                    raise PlanningRefused("RC1_ACTION_VERSION_CONFLICT", "Review the changed action before replay")
    return Index(tuple(events[key] for key in sorted(events)))
