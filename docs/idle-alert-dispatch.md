# Idle alert dispatch

The 15-minute local PAPER trace recorded 25,957 SQL executions from the alert
dispatcher, including 3,242 transaction starts and 526 distinct backend PIDs.
The deployed two-second loop starts a new session, runs a write-capable claim
path and reconstructs automation health even when no delivery is due. The full
health read performs evidence and catalog authentication alongside the much
smaller current scheduler checks.

Keep the existing dispatcher and durable outbox. A short read on its reused
database connection looks for a due pending row or expired delivery claim at
the existing polling cadence. These are wake conditions only. The fenced
claim still owns ordering, eligibility, recovery, locking, and delivery.
Run the original work on startup or if the probe is unavailable. This uses
existing rows and deadlines and needs no database migration, notification
trigger, or extra service. History reconstruction retains its existing
bounded batch and independent interval. Check for previously removed test
devices at that maintenance interval. Direct device cancellation and delivery
fencing retain their current paths.

A full health observation may take long enough for another connection to
commit urgent work or for a claim to expire. Its earlier empty outbox sample
cannot authorize skipping the post-observation claim. Read the due predicate
again after a full observation that began with an empty sample. An unavailable
due read still calls the original claim. The quiet path, with no intervening
full observation, needs one sample. Qualify the interleaving with two database
connections, enqueueing a critical alert from the producer inside the sender's
health observation, and require delivery before its next sleep.

The delivery claimant takes its complete attempt identity from the claiming
update and returns it only after commit. Reading the alert again by ID after
that commit could return a successor's attempt if the old claimant slept
through expiry. Immediately before invoking an adapter, read the exact holder,
attempt and live deadline in PostgreSQL and end that short transaction. A
refused or ambiguous claim produces no transport call and no result write.
This check leaves the retry horizon and recipient fencing intact. Network
acceptance without a durable result still uses the same provider idempotency
key and the existing expired-claim recovery. Qualify reclaim between commit
and return, including the same holder with a higher attempt, and commit with
a lost response followed by expiry and recovery.

A leadership episode is cleared only if the final recovery sample still
belongs to the current generation, lease holder and fence. Evaluate that
condition and the original sample expiry inside the cursor's closing UPDATE,
using one PostgreSQL snapshot and one current clock sample. The cursor is
already locked. The check acquires no control, lease or instance row locks and
calls no writer. A mismatched or expired sample breaks continuity without
clearing the durable incident. Qualify an intervening generation change on a
separate connection while the original healthy sample is still within expiry.

The existing process supervisor still bounds a stalled dispatcher. A remote
half-open TCP session can wait for the supervisor because server statement
timeout begins when PostgreSQL receives the query. Ordinary closed sessions
are discarded and retried on the configured poll interval. The local release
keeps the current transport and watchdog configuration.

While a canonical observation shows a healthy, resolved, inactive scheduler,
use a small current witness to decide whether the next poll needs the full
notification health observer. Bracket the canonical observation with the same
database incarnation, control generation/history head, operational revision,
observation evidence/coverage heads, DDL epoch and leader identity before
granting a bounded quiet interval. The witness never publishes health or
advances incident recovery. Every poll still checks the current holder,
heartbeat and lease against database time, the relevant cycle deadline and
callback state, and the existing incident cursor. Changes, due or negative
conditions, unrecognized schema, clock regression, connection loss, or an
active incident require the original observation. Resolved quiet intervals
can postpone a full read for at most eight seconds (or the existing poll
interval if already longer) from the start of the canonical observation.
This periodic full observation also detects unsupported/untracked changes.
The terminal red payloads, continuity/expiry logic, and coalescing remain
owned by the canonical observer and never use the small witness as evidence.

Perform canonical health observation using short repeatable-read read-only
transactions on the native psycopg connection. The observer already ends
its independent stages and retains the fresh late lease/control comparison.
This permits the existing catalog proof to re-use its bounded material
under its own guarded invalidation. Release the transaction before transport
or sleep. Reuse one connection and disconnect conservatively after database
errors. Keep durable dispatcher heartbeat independent of full automation
health, paced at the earlier of eight seconds or one third of its configured
freshness allowance, with the existing polling interval as a lower bound.
Retain supervisor progress and heartbeat validation separately. A failed
health read still permits a committed critical alert to be claimed before
reporting the read failure. A successfully delivered alert still gets its
transport result recorded durably.

Qualify an unchanged quiet loop, durable outbox commit/expiry, significant
revision changes, missing/expired leadership, callback and cycle deadlines,
canonical fallback time, reconnect, legacy schema and the aborted-health
read followed by committed critical delivery. Run targeted regressions for
alert ownership, incident episodes, cancellation, and bounded history repair.
