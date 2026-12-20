"""Check the full dated capture before narrowing the current portfolio scope."""

from datetime import date

from . import rc1_event_parser
from .alpaca_paper import parse_nonzero_uuid
from .planning import PlanningRefused
from .rc1_actions import Capture, fingerprint
from .rc1_event_terms import Listing
from .v3_actions import Dividend


def _conflict():
    return PlanningRefused("RC1_PRIOR_ACTION_CONFLICT", "Review the changed action before advancing")


def dividend_versions(capture, items):
    """Bind each ordinary payment to its exact source without changing older terms."""
    keys = {str(item.provider_id) for item in items if isinstance(item.event, Dividend)}
    if not keys:
        return {}
    versions = {r["id"]: fingerprint("cash_dividends", r) for r in capture.groups.get("cash_dividends", ())
                if r.get("id") in keys}
    if versions.keys() != keys:
        raise _conflict()
    return versions


def _original_payment(session, term, listing, kind, row):
    # Pre-version openings retain normalized economic terms and the original listing.
    try:
        sid = term["event"]["security_id"]
        group = rc1_event_parser.parse(sid, session, Listing.model_validate(listing), [(kind, row, True)])
        item, = group.evidence()
        return (item.event == Dividend.model_validate(term["event"])
                and str(item.payable) == term["payable"] and not row.get("stock_movements"))
    except (KeyError, TypeError, ValueError, PlanningRefused):
        return False


def _overlaps(db, capture, prior):
    # Read only the compact registry before selecting the affected opening evidence.
    registered = {key for key, in db.execute("SELECT action_id FROM stocker_sim.action_ids")}
    if not registered:
        return {}
    current = {}
    for kind, rows in capture.groups.items():
        for row in rows:
            identifier = parse_nonzero_uuid(row.get("id"))
            if identifier in registered:
                current[identifier] = kind, row
    if prior:
        for row in prior.groups.get("cash_dividends", ()):
            identifier = parse_nonzero_uuid(row.get("id"))
            if identifier in registered and str(capture.start) <= row["process_date"] <= str(capture.end):
                current.setdefault(identifier, None)
    return current


def verify(db, day: date, capture: Capture, *, prior: Capture | None = None) -> None:
    """Match earlier decisions by provider ID, even after a date or participant moved."""
    current = _overlaps(db, capture, prior)
    if not current:
        return
    for identifier, session, term, versions, listing in db.execute("""
        SELECT i.action_id, a.session, term, a.evidence->'dividend_versions',
               a.evidence->'listings'->(term->'event'->>'security_id')
        FROM stocker_sim.action_ids i JOIN stocker_sim.opening_actions a USING (plan_request_id)
        CROSS JOIN LATERAL jsonb_array_elements(a.evidence->'terms') AS term
        WHERE a.session < %s AND i.action_id = ANY(%s) AND i.action_id::text = term->>'action'
          AND term->'event'->>'kind' IN ('conversion', 'dividend')
    """, (day, list(current))):
        if current[identifier] is None:
            raise _conflict()
        kind, row = current[identifier]
        if term["event"]["kind"] == "conversion":
            expected = term.get("acquisition")
        elif versions is None:
            if not _original_payment(session, term, listing, kind, row):
                raise _conflict()
            continue
        else:
            expected = versions.get(str(identifier)) if isinstance(versions, dict) else None
        if expected != fingerprint(kind, row):
            raise _conflict()
