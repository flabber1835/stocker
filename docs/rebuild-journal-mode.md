# Reject simulator journals at the PAPER session boundary

Use the approval schema as the positive PAPER marker and reject any
database with the simulator namespace, even when it has zero rows.
Check under the same account lock as order entry, before invoking the
session callback. The manual buy, sell, approval, opening, scheduled
jobs and supervised commands all pass through this boundary.

Serialize both initializers with this lock and refuse cross-mode upgrades.
An existing journal may still be upgraded in its own mode. Do not erase,
convert or auto-repair a mixed journal. Investigate it separately.
