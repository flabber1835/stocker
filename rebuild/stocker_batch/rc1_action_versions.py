"""Check the full dated capture before narrowing the current portfolio scope."""

from datetime import date

from . import rc1_event_parser, v3_feed
from .alpaca_paper import parse_nonzero_uuid
from .planning import PlanningRefused
from .rc1_actions import Capture, fingerprint
from .rc1_event_terms import Listing
from .v3_actions import CashDeal, Dividend


PAYMENTS = {"dividend_versions": (Dividend, "cash_dividends"), "cash_versions": (CashDeal, "cash_mergers")}


def _conflict():
    return PlanningRefused("RC1_PRIOR_ACTION_CONFLICT", "Review the changed action before advancing")


def payment_versions(capture, items):
    """Bind each cash payment to its exact source without changing older terms."""
    versions = {}
    for field, (event, family) in PAYMENTS.items():
        keys = {str(item.provider_id) for item in items if isinstance(item.event, event)}
        if not keys:
            continue
        versions[field] = {r["id"]: fingerprint(family, r) for r in capture.groups.get(family, ())
                           if r.get("id") in keys}
        if versions[field].keys() != keys:
            raise _conflict()
    return versions


def _original_payment(session, term, listing, reviews, kind, row):
    # Pre-version openings retain normalized economic terms and the original listing.
    try:
        sid = term["event"]["security_id"]
        deal = None
        if term["event"]["kind"] == "cash":
            review, = (r for r in reviews if r["terms"]["security_id"] == sid)
            deal = v3_feed.ReviewedDeal.model_validate(review)
            expected = CashDeal.model_validate(term["event"])
        else:
            expected = Dividend.model_validate(term["event"])
        group = rc1_event_parser.parse(sid, session, Listing.model_validate(listing), [(kind, row, True)], deal=deal)
        item, = group.evidence()
        return item.event == expected and str(item.payable) == term["payable"] and not row.get("stock_movements")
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
    for identifier, session, term, versions, listing, reviews in db.execute("""
        SELECT i.action_id, a.session, term, a.evidence->((term->'event'->>'kind') || '_versions'),
               a.evidence->'listings'->(term->'event'->>'security_id'), a.evidence->'reviews'
        FROM stocker_sim.action_ids i JOIN stocker_sim.opening_actions a USING (plan_request_id)
        CROSS JOIN LATERAL jsonb_array_elements(a.evidence->'terms') AS term
        WHERE a.session < %s AND i.action_id = ANY(%s) AND i.action_id::text = term->>'action'
          AND term->'event'->>'kind' IN ('conversion', 'dividend', 'cash')
    """, (day, list(current))):
        if current[identifier] is None:
            raise _conflict()
        kind, row = current[identifier]
        if term["event"]["kind"] == "conversion":
            expected = term.get("acquisition")
        elif versions is None:
            if not _original_payment(session, term, listing, reviews, kind, row):
                raise _conflict()
            continue
        else:
            expected = versions.get(str(identifier)) if isinstance(versions, dict) else None
        if expected != fingerprint(kind, row):
            raise _conflict()
