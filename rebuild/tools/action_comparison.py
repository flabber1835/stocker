"""Offline comparison of hypothetical opening terms. No book, prices or account effects."""

from collections import Counter
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from typing import Literal

from stocker_batch import rc1_action_index, rc1_actions, rc1_formation
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused, closing_calendar, session_input
from stocker_batch.v3_actions import Dividend, Split
from tools import paired_dividends


@dataclass(frozen=True)
class Group:
    session: date
    security_id: str
    components: int
    baseline: str | None
    component_error: str | None
    scope_error: str | None
    incomplete_roles: bool = False

    @property
    def outcome(self) -> Literal["invalid", "refused", "stricter", "matched"]:
        """A native refusal is final. Only approved groups get component checks."""
        if self.baseline == "INVALID_DISTRIBUTION_INPUT":
            return "invalid"
        if self.baseline is not None:
            return "refused"
        return "stricter" if self.component_error or self.scope_error or self.incomplete_roles else "matched"


def _invalid():
    return PlanningRefused("ACTION_COMPARISON_INCOMPLETE", "Check the opening groups against the entire capture")


def _inventory(panel, capture):
    # Independently reconstruct the original distribution scope, including
    # unresolved identities. An absent group cannot be compared as a quiet day.
    days = panel.days
    if (len(days) <= 300 or days != tuple(sorted(set(days)))
            or days != tuple(closing_calendar(days[-1]).sessions_in_range(days[0], days[-1]).date)
            or action_window(days[0], days[-1]) != (capture.start, capture.end)):
        raise _invalid()
    keys = {stock.asset.ticker: key for key, stock in panel.stocks.items()}
    if (not keys or len(keys) != len(panel.stocks)
            or any(str(stock.asset.asset_id) != key for key, stock in panel.stocks.items())):
        raise _invalid()
    expected = Counter()
    for kind in ("cash_dividends", "forward_splits", "reverse_splits"):
        for row in capture.groups.get(kind, ()):
            day = session_input(row["ex_date"])
            key = keys.get(row["symbol"])
            if key and days[300] <= day <= days[-1]:
                expected[day, key, rc1_actions.fingerprint(kind, row)] += 1
    observed = Counter()
    openings = set(days[300:])
    for (day, key), records in panel.events.items():
        if day not in openings or not records:
            raise _invalid()
        for kind, row, _ in records:
            observed[day, key, rc1_actions.fingerprint(kind, row)] += 1
    if observed != expected:
        raise _invalid()


def _incomplete(index, day):
    try:
        index.require_complete_roles(day)
    except PlanningRefused:
        return True
    return False


def _scope(index, day, symbol, records):
    codes = [row.get("old_cusip" if kind == "reverse_splits" else "cusip") for kind, row, _ in records]
    try:
        related = index.related(day, symbol, codes[0], codes=codes[1:])
    except PlanningRefused as error:
        return error.reason
    expected = {rc1_actions.fingerprint(kind, row) for kind, row, _ in records}
    found = {event.fingerprint for event in related}
    if not expected <= found:
        return "MISSING_PARTICIPANT"
    if found - expected:
        return "POSSIBLE_OVERLAP"
    return None


def _components(panel, day, key, records, actions):
    if all(kind == "cash_dividends" for kind, _, _ in records):
        try:
            paired_dividends.distinct(panel, day, key)
            projection = paired_dividends._components(panel, day, key)
            projection.bar_rate()
        except PlanningRefused as error:
            return error.reason
        expected = Counter((p.source, p.rate) for p in projection.payments)
        if (any(not isinstance(a, Dividend) or a.security_id != key for a in actions)
                or Counter((a.source, a.per_share) for a in actions) != expected):
            return "DIVIDEND_COMPONENT_MISMATCH"
        return None
    if len(records) != 1 or len(actions) != 1:
        return "UNSUPPORTED_COMBINATION"
    kind, row, matched = records[0]
    split = actions[0]
    if (kind not in ("forward_splits", "reverse_splits") or matched is not True
            or not isinstance(split, Split) or split.security_id != key
            or split.ratio != Fraction(row["new_rate"]) / Fraction(row["old_rate"])
            or split.ratio == 1 or (split.ratio < 1) != (kind == "reverse_splits")):
        return "SPLIT_MISMATCH"
    return None


def compare(panel: rc1_formation.Panel, capture: rc1_actions.Capture) -> tuple[Group, ...]:
    """Compare every distribution group in a validated panel and its original capture.

    Agreement checks component preservation and potential participant conflicts.
    It cannot independently establish eligibility, price continuity or ownership.
    """
    index = rc1_action_index.build(capture.groups)
    _inventory(panel, capture)
    rows = []
    for (day, key), records in sorted(panel.events.items()):
        scope = _scope(index, day, panel.stocks[key].asset.ticker, records)
        baseline = component = None
        try:
            actions = rc1_formation._actions(panel, day, key)
        except PlanningRefused as error:
            baseline = error.reason
        except ValueError:
            # Invalid source terms (for example a missing payable date) are
            # distinct from a rule refusal. Continue the diagnostic only.
            baseline = "INVALID_DISTRIBUTION_INPUT"
        else:
            component = _components(panel, day, key, records, actions)
        rows.append(Group(day, key, len(records), baseline, component, scope, _incomplete(index, day)))
    return tuple(rows)
