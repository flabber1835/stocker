"""Explain an actual-panel refusal in scratch. No new screen or admission decision."""

from datetime import date
from decimal import Decimal
import re
from uuid import UUID

from stocker_batch import aegis_notices, aegis_panel, rc1_actions, testudo_collection as collection
from stocker_batch.aegis_books import require
from stocker_batch.planning import PlanningRefused, session_input

from . import rate_rule
from .difference import _action_fields


def _scope(error, comparison):
    require(type(error) is PlanningRefused and error.reason == "TESTUDO_ANNOUNCEMENT_CONFLICT")
    path = (comparison, rate_rule.rate_screen, rate_rule._compare, rate_rule._actual,
            aegis_panel.roll, aegis_panel._actions, collection.check_announced)
    frames = []
    trace = error.__traceback__
    while trace is not None:
        frames.append(trace.tb_frame)
        trace = trace.tb_next
    require(len(frames) >= len(path) and all(f.f_code is fn.__code__
                                            for f, fn in zip(frames[-len(path):], path, strict=True)))
    panel, check = (f.f_locals for f in frames[-2:])
    snapshot = panel["snapshot"]
    require(check["session"] == date(2026, 12, 30) and check["day"] == date(2026, 12, 31)
            and len(snapshot["books"]) == 63 and snapshot["session"] == str(check["session"])
            and check["carry"] == aegis_notices.carried(snapshot, panel["required"]))
    return panel, check


def _conflicts(check):
    # Use the original window and overlap closure. The check's pending map may
    # already include a legitimately rolled notice by the time of refusal.
    announced = check["announced"]
    actions, carry = check["actions"], check["carry"]
    pending = {a.event: a for a in announced(actions)}
    current = set(pending)
    prior = tuple(announced(check["previous"]))
    require(prior == check["prior"])
    conflicts = {}
    for source, rows in (("P", prior), ("C", carry)):
        for old in rows:
            new = pending.get(old.event)
            if new == old:
                continue
            if new is None and old.processed < actions.start and old.due > check["day"]:
                pending[old.event] = old
                continue
            if not conflicts:
                require(old == check["item"] and pending == check["pending"])
            # Never insert a refused term. Two carried revisions of the same
            # event must stay distinct, even if they have the same due date.
            key = old, new, old.event in current
            sources = conflicts.setdefault(key, set())
            sources.add(source)
    require(conflicts)
    return conflicts


def _records(capture, wanted):
    # Index by UUID, not a ticker/date guess. Include rows outside the
    # announced subset to distinguish a scope change from disappearance.
    found = {}
    rc1_actions.check_families(capture.groups)
    for kind, rows in capture.groups.items():
        for row in rows:
            event = UUID(row["id"].strip())
            if event in wanted:
                require(event not in found)
                found[event] = kind, row
    return found


def _matches(record, item):
    if record is None or item is None:
        return False
    kind, row = record
    when = row.get("ex_date") or row.get("effective_date") or row["process_date"]
    return collection._announcement(kind, row, when) == item


def _dependency(panel, item, old, new):
    state, keys = panel["snapshot"], set()
    changes = panel["changes"] or {}
    for key, asset in panel["assets"].items():
        if asset["sid"] not in panel["required"]:
            continue
        names = {asset["ticker"]}
        codes = {asset["cusip"]} if asset.get("cusip") else set()
        if key in changes:
            name, _, _, change, _ = changes[key]
            names.add(name)
            codes.add(change["old_cusip"])
        # A carried fingerprint can outlive its raw row. Use its original
        # tracked listing, never infer ownership from a similar symbol.
        watches = state.get("announcements", {}).get(key, ())
        if (any(collection.Announcement.model_validate(term) == item for term in watches)
                or any(r and rc1_actions.overlaps(*r, names, codes) for r in (old, new))):
            keys.add(key)
    if len(keys) != 1:
        return "UNKNOWN", "????"
    asset = panel["assets"][keys.pop()]
    symbol, sid = asset["ticker"], asset["sid"]
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol):
        symbol = "UNKNOWN"
    books = [p.book for p in state["books"].values()]
    bits = [any(lot.security_id == sid for book in books for lot in getattr(book, field))
            for field in ("holdings", "entries", "claims")]
    return symbol, "".join("1" if yes else "0" for yes in (*bits, sid in state["prices"]))


def _value(row, name):
    if name not in row:
        return "X"
    value = row[name]
    if value is None:
        return "N"
    if name in {"special", "foreign"} and type(value) is bool:
        return "T" if value else "F"
    if name == "currency" and type(value) is str and re.fullmatch("[A-Z]{3}", value):
        return value
    if name.endswith("_date") and type(value) is str:
        try:
            if 1900 <= session_input(value).year <= 2099:
                return value
        except ValueError:
            return None
    if name in {"rate", "old_rate", "new_rate"} and type(value) in (Decimal, int):
        amount = Decimal(value)
        if (amount.is_finite() and not amount.is_signed() and amount.adjusted() <= 7
                and amount.as_tuple().exponent >= -18):
            return format(amount, "f")
    return None


def _fields(old, new):
    if not old or not new:
        return "none"
    if old[0] != new[0]:
        return "other"
    kind, before = old
    after = new[1]
    fields = []
    for name in _action_fields(kind, before, after).split(","):
        if name not in {"symbol", "cusip", "other"}:
            left, right = _value(before, name), _value(after, name)
            if left and right and left != right:
                name += f"={left}>{right}"
        fields.append(name)
    return ",".join(fields) or "none"


def report(error, comparison):
    panel, check = _scope(error, comparison)
    conflicts = _conflicts(check)
    wanted = {item.event for item, _, _ in conflicts}
    prior = _records(check["previous"], wanted)
    current = _records(check["actions"], wanted)
    result = b"R553"
    for index, ((item, competing, active), sources) in enumerate(conflicts.items()):
        if index == 32:
            return result + b"|MORE"
        require(check["session"] < item.due and item.due.year <= 2099)
        old, new = prior.get(item.event), current.get(item.event)
        if not _matches(old, item):
            require(sources == {"C"})
            old = None
        if active:
            require(_matches(new, competing))
            status = "CHANGED"
        elif competing is not None:
            candidate = prior.get(item.event)
            new = candidate if _matches(candidate, competing) else None
            status = "CARRIED"
        else:
            status = "FILTERED" if new else "MISSING"
        symbol, flags = _dependency(panel, item, old, new)
        kind = old[0] if old else "unknown"
        source = "B" if len(sources) == 2 else next(iter(sources))
        fields = _fields(old, new)
        row = f"|{symbol}:{kind}:{item.due}:{source}:{status}:{flags}:{fields}".encode("ascii")
        reserve = len(b"|MORE") if index + 1 < len(conflicts) else 0
        if len(result) + len(row) + reserve > 8192:
            return result + b"|MORE"
        result += row
    return result
