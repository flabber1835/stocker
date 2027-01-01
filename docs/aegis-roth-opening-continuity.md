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

## 5.27 · Final simulated send time

In the stepped exercise the last validation can itself use the remaining
time. Keep the original check after committing possible delivery. Check
the clock again at handoff **after** account validation, permission checks
and encoding the order. Prepare the bounds before sampling that clock.
Use the oldest observation, including each asset. Permit exactly two
seconds of age, never the exclusive end of the opening. Reject a missing,
invalid or regressing clock. Keep the original permission requirement.
The final permission was observed at or after the delivery marker, so it
cannot outlive the older inventory budget by extending that budget.

If the final check fails, stop with the existing evidence hold and retain
the possible-delivery record. The next step may only look up that intent.
Never assume a failed handoff proves the absence of an order. Continue
to allow reconciliation outside the opening. Preserve the independent
fixed-cap fixtures. No new transport, broker access, trade authority,
owner clearance or changes to the installed package.

In the complete synthetic opening, account identity must precede the five
other requests in each batch. Include that cost twice in the same budget.
Pass the group's exclusive reservation end into the stepped dispatcher.
If the reservation expires first, the send must stop even when the
observations remain fresh. Do not constrain later lookups to that group.

Treat the pre-commit marker time as a conservative lower bound. Once the
simulated call returns or loses its response, tighten the stored attempt
time to the sampled handoff time under the same gate lock before accepting
any observation. An earlier fill or regressing receipt must leave an
incident. Preserve this bound across subsequent polls and recovery. A
crash before this transaction commits leaves the original durable marker
in force. Never reset it or infer that the order can be repeated.

Simulate the delay at validation and encoding separately. Check exact
boundaries, restoration and no duplicate submission after a stop.

## 5.62 · Stop during lookup and loss of the writer

The fixture writer keeps its session advisory lock through every step.
Before looking up an already attempted order, commit any missing-receipt
stop. Release the gate row lock during the lookup and its observation
clock. This allows an independent stop to commit before a stalled lookup
returns. A competing worker must still see a busy writer. Lock the gate
again and verify the pending identity and prior state before recording the
result. Reconcile a late fill even under a stop. Preserve the earliest
stop reason and allow no new submission from the lookup.

Keep the gate locked throughout a new send. After encoding and the last
clock callback, require a response from the same PostgreSQL transaction
that holds the gate. Recheck the binding, disabled rehearsal state, absence
of a stop and restore fence, and exact outstanding marker. A lost connection
or missing proof must prevent dispatch. A previously committed possible
delivery remains unresolved and lookup-only. An unavailable database can
also prevent writing a new hold. Require independent verification on a
fresh connection before relying on the result.

For the compound simulation, include elapsed monotonic time for the final
check in the freshness, opening, reservation and rotation vetoes. Round
elapsed nanoseconds up to microseconds. This can shorten the remaining
budget only. Preserve the simulated clock as the journal timestamp and
the historical fixed-cap clock boundary tests.

These checks narrow the gap between database validation and a synthetic
send. They provide no atomic commit with a broker. A stop requested during
an in-flight send can still wait for that transaction. Treat an unconfirmed
stop as unresolved. A committed stop alone cannot establish that an external
transfer is safe. No production writer, account access, operator interface
or change to installed tasks is part of this exercise.

## 5.63 · Stop during a compound submission

The compound rehearsal keeps one stop reason on the gate. A worker waiting
for a simulated submission must let an operator commit that reason and read
it back on independent connections. Neither a second request nor a subsequent
incident may replace the first reason. The same archive and restore checks
must preserve it. Keep fixed-cap fixtures and ordinary ledger operations
on their original locks.

Use [PostgreSQL row locks](https://www.postgresql.org/docs/16/explicit-locking.html#LOCKING-ROWS)
on the same singleton. Hold FOR KEY SHARE in the compound handoff transaction
and across the pre-marker clock callback. Operator stop and status take FOR
NO KEY UPDATE. Capture, restore and ordinary writes continue to require FOR
UPDATE. This keeps an incomplete receipt out of a snapshot. Retain the
session writer lock throughout. Do not add a second source of stop state.

Make the immutable binding a unique key on newly initialized compound
gates so a key-share lock protects it alongside the singleton identity.
The gate still forbids arming. Require this key before a new compound
attempt and under the handoff lock. Missing protection blocks new sends.
Existing evidence, outstanding lookups and stops must remain available
even without the new key. No migration or change to a working database.

Check for a stop again before committing a marker and in the final
same-transaction proof after encoding and the last clock callback.
A stop visible there prevents submission. Keep a committed marker
lookup-only. Once the final proof has taken its database snapshot, regard
the order as potentially in flight. A later stop may race with the call.
Record receipts, including late fills, without releasing the next order.
Preserve the marker across a crash and never retry the submission.

A committed stop records the instruction to block new orders. It cannot
prove that the worker has drained, that an in-flight call has ended or
that a transfer is safe. Verify independently, reconcile pending activity
and keep the transfer on hold until those checks pass. Other locks or
database failure can still prevent confirmation. Test timeouts, competing
writers, queued captures, binding changes and cold restore in disposable
databases. No production transport, permissions, operator UI or deployment.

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
