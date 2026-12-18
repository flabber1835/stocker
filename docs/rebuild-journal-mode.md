# Reject simulator journals at the PAPER session boundary

Use the approval schema as the positive PAPER marker and reject any
database with the simulator namespace, even when it has zero rows.
Check under the same account lock as order entry, before invoking the
session callback. The manual buy, sell, approval, opening, scheduled
jobs and supervised commands all pass through this boundary.

Serialize both initializers with this lock and refuse cross-mode upgrades.
An existing journal may still be upgraded in its own mode. Do not erase,
convert or auto-repair a mixed journal. Investigate it separately.

Use the same simulator namespace test when monitoring a due opening
and when qualifying a PAPER database for export or restore. An empty
simulator namespace is still a conflict. It must not disappear during
a data-only export or produce an all-clear opening report.

Each supervised plan must have its approval for the same account and
target date, including days with no orders. Check both directions before
approval and before opening or verifying a prepared plan. A lost approval
cannot turn an existing journal into a first opening. Keep lookup of an
already outstanding order separate from permission to advance the plan.
