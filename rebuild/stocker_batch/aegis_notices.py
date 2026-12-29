"""Keep announced terms and dated identity evidence independent of rolling prices."""

from collections import defaultdict

from . import aegis_issuer, ranking_window, rc1_actions, testudo_collection
from .planning import PlanningRefused


def dormant(snapshot, active):
    """Retain confirmed links only. A missing day always breaks the ranking window."""
    old = snapshot.get("identities", {})
    if not old.keys().isdisjoint(snapshot["assets"]):
        raise PlanningRefused("AEGIS_IDENTITY_CONFLICT", "Check duplicate active and dormant listings")
    saved = {key: row for key, row in old.items() if key not in active}
    for key, row in snapshot["assets"].items():
        if key not in active and not row["issuer"].startswith("UNRESOLVED:"):
            saved[key] = {k: row[k] for k in ("ticker", "sid", "issuer", "cusip", "figi", "issuer_evidence",
                                                        "issuer_conflict", "issuer_successor")
                          if k in row}
    return saved


def _participants(kind, record):
    names = rc1_actions._symbols(record)
    moves = rc1_actions.deliveries(kind, record)
    names.update(k for k, _ in moves if k)
    codes = {v for k, v in record.items() if k.endswith("cusip") and v}
    codes.update(code for _, code in moves if code)
    return names, codes


def affected(kind, record, by_code):
    names, codes = _participants(kind, record)
    names.update(by_code[v] for v in codes if v in by_code)
    return names


def carried(snapshot, required):
    return tuple(testudo_collection.Announcement.model_validate(term)
                 for key, terms in snapshot.get("announcements", {}).items()
                 if key in snapshot["assets"] and snapshot["assets"][key]["sid"] in required
                 for term in terms)


def missing_due(watches, assets, day, current):
    """Match even a due notice that already vanished before the previous capture."""
    for key, terms in watches.items():
        if key in assets and any(term["due"] <= str(day) and term["fingerprint"] not in current
                                 for term in terms):
            yield assets[key]["ticker"]


def track(snapshot, day, listings, previous, current):
    """Index notices even before a listing becomes required. Keep both sides of a revision."""
    by_name = defaultdict(set)
    by_code = defaultdict(set)
    for key, row in listings.items():
        by_name[row["ticker"]].add(key)
        if row.get("cusip"):
            by_code[row["cusip"]].add(key)
    watch = defaultdict(dict)
    for key, terms in snapshot.get("announcements", {}).items():
        if key in listings:
            for term in terms:
                if term["due"] > str(day):
                    watch[key][term["fingerprint"]] = term
    future = defaultdict(list)
    for index, capture in enumerate((previous, current)):
        for kind, rows in capture.groups.items():
            for row in rows:
                when = row.get("ex_date") or row.get("effective_date") or row["process_date"]
                if when <= str(day):
                    continue
                names, codes = _participants(kind, row)
                keys = {key for name in names for key in by_name.get(name, ())}
                keys.update(key for code in codes for key in by_code.get(code, ()))
                if keys:
                    term = testudo_collection._announcement(kind, row, when)
                    for key in keys:
                        watch[key][term.fingerprint] = term.model_dump(mode="json")
                        if index:
                            future[key, term.due].append((kind, row))
    return ({k: [watch[k][f] for f in sorted(watch[k])] for k in sorted(watch)}, future)


def warnings(state, unsupported):
    """Report risks for the next close without changing screening, votes or targets."""
    positions = {lot.security_id for p in state["books"].values()
                 for lot in (*p.book.holdings, *p.book.entries)}
    required = positions | state["prices"].keys()
    alerts = defaultdict(set)
    blocked = aegis_issuer.quarantined(state["assets"], state.get("identities"))
    for key, row in state["assets"].items():
        symbol, sid = row["ticker"], row["sid"]
        if row["issuer"] in blocked:
            alerts["AEGIS_ISSUER_CONFLICT"].add(symbol)
        if row["issuer"].startswith("UNRESOLVED:"):
            alerts["AEGIS_ISSUER_UNRESOLVED"].add(symbol)
            # Match the shared Testudo twenty-session review lead time.
            if None not in row["closes"][-(ranking_window.LOOKBACK + 1 - 20):]:
                alerts["AEGIS_ISSUER_NEAR_RANKING"].add(symbol)
        if sid in required:
            if not row.get("cusip"):
                alerts["AEGIS_CUSIP_MISSING"].add(symbol)
            for due, cash_only in unsupported.get(key, ()):
                if not cash_only or sid in positions:
                    alerts["AEGIS_ACTION_REVIEW"].add(f"{due} {symbol}")
    return {reason: sorted(alerts[reason]) for reason in sorted(alerts)}
