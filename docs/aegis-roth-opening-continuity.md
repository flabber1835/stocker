# 5.21 · Opening checks in the offline Roth rehearsal

The [continuous mandate](aegis-roth-continuous.md) remains disarmed.
Only simulated inputs, the existing fixture order peer and disposable
PostgreSQL databases participate. These checks grant no new read access,
install nothing and cannot authorize spending. Keep the 5.15 reader, 5.19
package and [one-time comparison](aegis-roth-funding-rehearsal.md) separate.

## Time and completeness

Measure from the first request in the first complete inventory batch
through the decision time, including the second batch and the broker clock.
Use supplied timestamps for every simulated reply. Accept at most two
seconds, inside the same eligible exchange opening from minute two inclusive
through minute fifteen exclusive. Use the exchange calendar for the close
and next opening. Require a consistent, open broker clock in that interval.
Do not restart the budget on receipt or on a subsequent page.

Within each batch, independent responses can arrive out of order. Verify the
complete activity page chain in sequence. Cover every expected asset exactly
once per batch, including exits, new names and BIL, up to 41 distinct assets.
Use two complete, non-overlapping batches in time order, then a clock reply.
Reject inconsistent identities, reversed or future timestamps, missing
parts, unrecognized replies or conflicting stable account facts. Reuse
the private inventory comparison and retain unknown obligations and the
original observation age. A synthetic timing result establishes only the
software boundary. Require separate measurements on a real reader before
any live decision.

## Rotation funding

A rotation that elects to reuse posted proceeds requires affirmative
permission before its sale group is claimed. Check it again on each new
sale and each replacement buy. Keep the existing posting and inventory
checks after sales. A flag is never evidence of a fill, fee amount or
available cash. An unknown, stale or refused permission stops the exercise
for owner review. There is no automatic release. A settled-only rotation
must already fit in independently available cash before selling. A pure
sale, formation, idle session or outstanding-order lookup does not consume
sale proceeds and requires no such permission.

Keep the stop durable, including before the first intent. Require a fresh
positive reply before writing the possible-delivery marker. Check again
after the commit and before the simulated send, within the original
freshness budget. Once delivery is marked possible, preserve UNKNOWN and
allow only reconciliation of that identity on any interruption. Never
suppress lookups when a stop or missing permission prevents new sales.
Keep legacy fixed-cap exercise fixtures separate from the continuous path.

For the stepped dispatcher, use a simulated permission that identifies the
account, mandate and exact opening plan. Require an explicit positive
decision, observed no earlier than this account observation and no later
than the decision time. After the delivery marker require an observation
at or after that marker. Apply the same two-second bound. A Boolean alone
is insufficient. Sample the callback outside the stop lock. The simulated
permission carries no broker authority. Keep the journal and historic
receipts unchanged.

Stop for review on an unaffordable replacement group, including before
claim. Before every remaining sale recheck the exposure limit and the
optimistic funding bound. Replace all completed sale estimates with
their actual posted net cash and fees. Only remaining sales can contribute
a close-price estimate to that veto. Never use the estimate to fund a buy.
An early or invalid opening probe must still fail the ordinary guard and
must not create a funding incident.

## No-order sessions

An empty intent tuple is a durable opening claim. Require an independent
current inventory confirmation even on a day with no trades. An unconfirmed
opening blocks the next session across a restart and cold restore. Repeated
confirmation must be idempotent, without broker requests. Test a subsequent
repriced session from the same confirmed predecessor and comparison against
an isolated restore. Only the unfenced fixture can advance. A missed or
unreconciled opening still requires explicit recovery.
