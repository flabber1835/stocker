"""Admission budget for the disarmed compound journal, never a filter on incoming receipts."""

from . import guard_recovery, pacing
from .guard import Plan
from .guard_journal import Intent, _require


# A single snapshot including the current Stage and all its delivery rows.
# The journal contains bounded ASCII records. PostgreSQL JSON text includes
# spacing absent from the canonical image. An incident requires a stopped ledger.
_USAGE = """
    SELECT h.events, h.used, d.orders, d.observations,
           (SELECT count(*) FROM roth_execution.confirmed),
           EXISTS (SELECT 1 FROM roth_execution.incidents)
      FROM (SELECT count(*) AS events, sum(octet_length(event::text)) AS used
              FROM roth_execution.history WHERE account = %s) h
     CROSS JOIN (SELECT count(*) AS orders,
                        coalesce(sum(octet_length(seen::text)), 0) AS observations
                   FROM roth_execution.delivery) d
"""


def require_room(ledger, plan: Plan, group: tuple[Intent, ...], *, paired=False) -> None:
    """Budget the untouched suffix at provisional claim and before each new delivery."""
    from . import execution_recovery, vault

    events, used, deliveries, observed, confirmed, incident = ledger.execute(_USAGE, (plan.account,)).fetchone()
    _require(events > 0 and deliveries >= len(group) and not incident)

    # Only the sale leg needs a future Stage. At the purchase claim the
    # sale observations, receipts and confirmation are already in the counts.
    replacements = sum(line.buy > 0 for line in plan.lines) if group and group[0].side == "sell" else 0
    second = int(replacements > 0)
    pending = len(group) + replacements
    # The POST itself and every planned poll may each advance the order.
    # Dispatch serializes attempts. Reserve one extra batch for the in-flight
    # order and renew that margin before attempting another command.
    receipts = pending * (1 + pacing.ROTATION_POLLS) + (pacing._LIMIT if pending else 0)
    total = events + receipts + second
    # Include array delimiters and the inner account, state digest and version.
    inner = used + 512 * receipts + (64 << 10) * second + total + 512
    _require(total <= guard_recovery._MAX_EVENTS and inner <= guard_recovery._LIMIT)

    # Each delivery has a request digest, bounded client ID, flags and two
    # timestamps. Charge existing observations by size and reserve 1 KiB per
    # pending observation plus 1 KiB for four paired partials. Include
    # confirmation proofs for all remaining legs.
    orders = deliveries + replacements
    proofs = confirmed + 1 + second
    _require(max(orders, proofs) <= guard_recovery._MAX_EVENTS)
    outer = inner + 1024 + 512 * orders + observed + (2048 if paired else 1024) * pending + 256 * proofs
    if pending:
        outer += 6144 if paired else 4096  # One incident with both the previous and the incoming observation.
    _require(outer <= execution_recovery._LIMIT)
    _require(outer + len(vault.MAGIC) + 1024 + 1 <= vault.LIMIT)
