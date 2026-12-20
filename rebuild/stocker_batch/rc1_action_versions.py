"""Check the full dated capture before narrowing the current portfolio scope."""

from datetime import date

from .alpaca_paper import parse_nonzero_uuid
from .planning import PlanningRefused
from .rc1_actions import Capture, fingerprint


def verify(db, day: date, capture: Capture) -> None:
    """Match earlier decisions by provider ID, even after a date or participant moved."""
    previous = dict(db.execute("""
        SELECT i.action_id, term->>'acquisition'
        FROM stocker_sim.action_ids i JOIN stocker_sim.opening_actions a USING (plan_request_id)
        CROSS JOIN LATERAL jsonb_array_elements(a.evidence->'terms') AS term
        WHERE a.session < %s AND i.action_id::text = term->>'action'
          AND term->'event'->>'kind' = 'conversion'
    """, (day,)))
    if not previous:
        return
    for kind, rows in capture.groups.items():
        for row in rows:
            identifier = parse_nonzero_uuid(row.get("id"))
            if identifier in previous and previous[identifier] != fingerprint(kind, row):
                raise PlanningRefused("RC1_PRIOR_ACTION_CONFLICT", "Review the changed action before advancing")
