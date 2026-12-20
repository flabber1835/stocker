"""A single paged, dated source for ranking boundaries and opening evidence."""

from collections import defaultdict
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from fcntl import LOCK_EX, flock
import gzip
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

from .alpaca_data import DATA_ORIGIN, MarketData, _valid_page, action_window
from .alpaca_paper import parse_nonzero_uuid
from .paper_price_refresh import publish_bytes
from .planning import PlanningRefused, session_input

PATH = "/v1/corporate-actions"
MAX_PAGES = 1024
MAX_ROWS = 1_024_000
MAX_BYTES = 128 * 1024 * 1024
DOWNLOAD_SECONDS = 15 * 60
PREVIOUS_SCOPE = "delivery-v2"
DELIVERY_SCOPE = "participant-v3"

# Economic date, then the provider's participant prefixes. A processing date
# never establishes an economic date. Keep old and new identifiers separate.
_MERGER = ("effective_date", ("acquiree", "acquirer"))
ACTION_FAMILIES = {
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
    "redemptions": (None, ("security",)),
    "partial_calls": (None, ("security",)),
    "worthless_removals": (None, ("security",)),
    "name_changes": (None, ("old", "new")),
}
MERGERS = {kind for kind, terms in ACTION_FAMILIES.items() if terms == _MERGER}


def check_families(groups):
    """Check decision scope before filtering. Preserve raw captures for later review."""
    if not isinstance(groups, dict) or groups.keys() - ACTION_FAMILIES.keys():
        raise PlanningRefused("RC1_ACTION_SCOPE_UNPROVEN", "Review unknown corporate action families")


def _invalid():
    return PlanningRefused("RC1_ACTION_CAPTURE_INVALID", "Require a complete dated Alpaca action response")


def _symbols(row):
    # Capture validation retains the original top-level provider requirements.
    return {v for k, v in row.items() if v and (k == "symbol" or k.endswith("_symbol"))}


def extra_split_party(row):
    """Only the original listing and its reported successor may participate."""
    return any(key.endswith(("_symbol", "_cusip")) and key not in {"new_symbol", "old_cusip", "new_cusip"}
               and value not in (None, "") for key, value in row.items())


def check_event_dates(row):
    if row.get("effective_date") is not None and row.get("ex_date") not in (None, row["effective_date"]):
        raise _invalid()


def deliveries(kind, row):
    """Conflict hints only. A delivery never proves ownership or permits a posting."""
    check_event_dates(row)
    moves = row.get("stock_movements")
    if moves is None:
        return ()
    if not isinstance(moves, list) or (moves and kind != "reorganizations"):
        raise _invalid()
    result = []
    for move in moves:
        if (not isinstance(move, dict) or move.keys() - {"symbol", "cusip", "new_rate", "source_rate"}
                or any(isinstance(v, (dict, list)) for v in move.values())):
            raise _invalid()
        name, code = move.get("symbol"), move.get("cusip")
        if name == "":
            name = None
        if (not (name or code) or any(v is not None and (
                not isinstance(v, str) or not v or v != v.strip()) for v in (name, code))):
            raise _invalid()
        result.append((name, code))
    return tuple(result)


def overlaps(kind, row, symbols, cusips):
    moves = deliveries(kind, row)
    return (not symbols.isdisjoint(_symbols(row))
            or any(name in symbols or code in cusips for name, code in moves)
            or any(k.endswith("cusip") and v in cusips for k, v in row.items()))


def check_interval(groups, previous, day, names, codes):
    """Required identities include those absent from the new closing panel."""
    check_families(groups)
    if day - previous <= timedelta(days=1):
        return
    start, end = str(previous), str(day)
    for kind, rows in groups.items():
        for row in rows:
            when = row.get("ex_date") or row.get("effective_date") or row.get("process_date")
            if when and start < when < end and overlaps(kind, row, names, codes):
                raise PlanningRefused("RC1_ACTION_DATE_INVALID", "Review the non-session action before continuing")


@dataclass(frozen=True)
class Capture:
    start: date
    end: date
    groups: dict[str, list[dict]]

    def get(self, path, params, *, cusips=()):
        """Answer the held-name adapter from the exact frozen processing window."""
        check_families(self.groups)
        first, last = session_input(params["start"]), session_input(params["end"])
        if path != PATH or not self.start <= first <= last <= self.end:
            raise _invalid()
        names = set(params["symbols"].split(","))
        selected = {}
        for kind, rows in self.groups.items():
            matches = [r for r in rows if params["start"] <= r["process_date"] <= params["end"]
                       and overlaps(kind, r, names, cusips)]
            if matches:
                selected[kind] = matches
        return dict(corporate_actions=selected, next_page_token=None)


def _download(source, first, last, *, ids=None, online=True):
    params = dict(start=str(first), end=str(last), data_quality="all", limit=1000)
    groups, tokens = defaultdict(list), set()
    seen = set() if ids is None else ids
    deadline = monotonic() + DOWNLOAD_SECONDS if online else None
    size = count = 0
    for _ in range(MAX_PAGES):
        if deadline is not None and monotonic() >= deadline:
            raise _invalid()
        page = source._get_json(DATA_ORIGIN, PATH, params)
        if deadline is not None and monotonic() >= deadline:
            raise _invalid()
        if not _valid_page(page) or not isinstance(page.get("corporate_actions"), dict):
            raise _invalid()
        actions = page["corporate_actions"]
        if any(not isinstance(rows, list) for rows in actions.values()):
            raise _invalid()
        count += sum(map(len, actions.values()))
        size += len(json.dumps(page, default=_encode, separators=(",", ":")).encode())
        if count > MAX_ROWS or size > MAX_BYTES:
            raise _invalid()
        _validate(actions, first, last, seen)
        for kind, rows in actions.items():
            groups[kind].extend(rows)
        token = page["next_page_token"]
        if token in (None, ""):
            return groups
        if (not isinstance(token, str) or not token.strip() or token in tokens
                or not any(page["corporate_actions"].values())):
            raise _invalid()
        tokens.add(token)
        params = dict(params, page_token=token)
    raise _invalid()


def _validate(groups, first, last, ids, *, frozen=False):
    for kind, rows in groups.items():
        for row in rows:
            if not isinstance(row, dict):
                raise _invalid()
            identifier = parse_nonzero_uuid(row.get("id"))
            try:
                processed = session_input(row.get("process_date"))
                requires_ex = kind in {"cash_dividends", "forward_splits", "reverse_splits"}
                if requires_ex:
                    session_input(row.get("ex_date"))
                if requires_ex or not frozen:
                    check_event_dates(row)
                symbols = _symbols(row)
            except (TypeError, ValueError):
                raise _invalid() from None
            if (not identifier or identifier in ids or not first <= processed <= last or not symbols
                    or not all(isinstance(s, str) and s == s.strip() for s in symbols)):
                raise _invalid()
            ids.add(identifier)


def _encode(value):
    if isinstance(value, Decimal) and value.is_finite():
        return {"$amount": str(value)}
    raise _invalid()


def fingerprint(kind, row):
    payload = json.dumps((kind, row), sort_keys=True, default=_encode).encode()
    return sha256(payload).hexdigest()


def _decode(obj):
    return Decimal(obj["$amount"]) if obj.keys() == {"$amount"} else obj


def capture(root: Path, source: MarketData | None, first: date, last: date) -> Capture:
    if first > last:
        raise _invalid()
    start, end = action_window(first, last)
    if source is not None:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    result, ids = defaultdict(list), set()
    current = start
    with ((root / ".actions.lock").open("a") if source is not None else nullcontext()) as lock:
        if lock is not None:
            flock(lock, LOCK_EX)
        while current <= end:
            through = min(date(current.year, 12, 31), end)
            path = root / f"actions-v1-{current}-{through}-asof-{last}.gz"
            scope = path.name.encode()
            if path.is_symlink():
                raise _invalid()
            if path.exists():
                raw = path.read_bytes()
                if raw[:32] != sha256(scope + raw[32:]).digest():
                    raise _invalid()
                groups = json.loads(gzip.decompress(raw[32:]), object_hook=_decode)
                _validate(groups, current, through, ids, frozen=True)
            else:
                if source is None:
                    raise PlanningRefused("RC1_ACTION_CAPTURE_MISSING", "Restore the prepared action file")
                groups = _download(source, current, through, ids=ids)
                content = json.dumps(groups, default=_encode, allow_nan=False).encode()
                if json.loads(content, object_hook=_decode) != groups:
                    raise _invalid()
                data = gzip.compress(content, compresslevel=1, mtime=0)
                publish_bytes(path, sha256(scope + data).digest() + data)
            for kind, rows in groups.items():
                result[kind].extend(rows)
            current = through + timedelta(days=1)
    return Capture(start, end, dict(result))
