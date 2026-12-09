"""Generation membership includes both directly owned and adopted cycles."""

# The first OFFSET 0 keeps the narrow ordering ahead of the membership probe.
# The second keeps that probe correlated to the candidate so PostgreSQL can
# stop without opening the event journal when the newest cycle is owned.
LATEST_ID_SQL = """
    SELECT candidate.cycle_id FROM (
        SELECT cycle_id,control_generation,decision_session,created_at
        FROM sentinel_automation_cycles
        ORDER BY decision_session DESC,created_at DESC OFFSET 0
    ) candidate
    WHERE candidate.control_generation={generation} OR EXISTS (
        SELECT FROM sentinel_automation_cycle_events e
        WHERE e.cycle_id=candidate.cycle_id AND e.control_generation={generation} OFFSET 0)
    ORDER BY decision_session DESC,created_at DESC LIMIT 1
"""

# Two independent presence tests let the direct owner short-circuit the event
# journal. The join in the adoption branch also requires a visible parent.
HAS_CYCLE_SQL = """(
    EXISTS (SELECT FROM public.sentinel_automation_cycles x
            WHERE x.control_generation=c.generation)
    OR EXISTS (SELECT FROM public.sentinel_automation_cycle_events e
               JOIN public.sentinel_automation_cycles x ON x.cycle_id=e.cycle_id
               WHERE e.control_generation=c.generation)
)"""

# Check only the indexed history of the blocked parent, including adopted
# transitions. The caller owns the exact or inclusive generation comparison.
BLOCKED_EVENT_SQL = """EXISTS (
    SELECT FROM public.sentinel_automation_cycle_events event
    WHERE event.cycle_id={cycle_id} AND event.to_state='BLOCKED'
      AND event.control_generation{generation_test} OFFSET 0)
"""
