# Lease-free automation waits

Production PAPER can release its execution permit after the canonical scheduler
has confirmed an idle wait. A normal opening wait may park before its prewarm
interval. A same-generation completed or state-only terminal cycle may park
before the next close. Superseded cycles keep their existing live
recovery-status observation.
A planless discovered cycle may park before preparation. A planless refresh
or preparation retry may release its lease for the explicit backed proof-busy
cause. A refresh waiting for closing prices keeps its live lease and observes
the same source-completion hint and retry deadline. The publication writer and
the waking scheduler can overlap at this boundary. Keeping the existing fence
lets the scheduler renew its heartbeat while the writer owns the financial
lock. Each financial operation still takes its ordinary lock. After any other
released wait, a completed but unsuccessful acquisition attempt records the
worker's own standby progress independently of leadership. The original
exchange schedule and persisted retry deadline continue to own the work.
A callback, recovery cycle, protected DAY order or
unresolved command never enters this state.

One transaction advances the expired lease fence and records PARKED progress in
the instance row. The lease deliberately expires at a fixed past timestamp.
This leaves a durable identity for watchdogs and denies even the old token
after a clock change. Standby recognizes this distinct state only while the
instance made recent progress and the original deadline is future. Manual
acquisition and generation changes still use the ordinary database fencing.
A parked process has no LeaderPermit. Broker-free background readers owned by
the active scheduler finish or are reaped before release. Every return to active orchestration uses
a new permit and the ordinary fresh financial gates before acting.
An unattended worker defers to a different scheduler's current PARKED progress
inside the existing exclusive acquisition transaction. A stale marker or work
that makes the park ineligible takes the normal takeover path. Explicit manual
acquisition still uses the ordinary writer lock.
Graceful shutdown withdraws the exact parked progress record. A dead worker
loses its progress at the original wait deadline or the 38-second freshness
bound, whichever comes first.
The worker uses the active path for the first two minutes after it acquires a
permit for each control generation, including on restart. Backed activation
continues to observe a current leader and advancing heartbeat under its
existing qualification gates, even when the process started before kill release.

After the control and authority hooks finish, the worker re-observes the exact
canonical scheduler proof under its current live fence before surrendering it.
Even a repeated PASS can update the physical control row. A missing or changed
witness keeps the live fence and lets the bounded active loop run a fresh tick.
The independent post-release check compares against the immediate pre-release
read so a concurrent commit at the handoff can still wake the worker.

The required authority verdict has one freshness duration shared by the
dashboard and scheduler. A released wait ends at the earliest original schedule
boundary, parked lifetime limit, or start of authority renewal. The renewal
start is measured from the current fenced PASS on PostgreSQL's clock. Reserve
time for the bounded observer, the control poll that collects its result, and
fence and publication work. A stale, missing or changed PASS cannot extend a
park. Control verification owns any in-flight observer and scheduled retry until
the active scheduler consumes its result. A lease release may reap quiescent
helpers. Cancellation before a financial callback remains a separate operation.

The initial implementation uses a bounded database observation every six
seconds while parked. It samples control, full bounded control event versions,
the exact current cycle lineage, global conflicting cycles and in-flight
commands, the qualified PAPER revision and DDL/database identity. Control
writers send a best-effort PostgreSQL wake in a bounded separate transaction
after the durable change commits. The worker commits LISTEN before its first
post-release observation and treats every socket wake as a request to reread.
Separate
runs bound the age of the parked proof to five minutes before canonical
rediscovery. The worker publishes a distinct instance heartbeat at most every
30 seconds. PostgreSQL observations end before waiting. Changed or unreadable
observations, owner/fence changes, invalid or regressed clocks, a due action and
stop leave the park path. Lost notifications, unsupported event loops and
direct writers remain covered by the bounded durable observation. Existing active control,
callback and watchdog deadlines continue.

Open prewarm takes the canonical scheduler's approved waiting plan. Its child
rechecks the scheduled cycle, control and pinned plan. The parked cutoff brings
the ordinary scheduler back ten minutes before execution. At close, a committed
source frontier or attestation advance wakes the regular retry audit through
the existing producer revision. A backed proof-busy close retry compares
bounded digests of the exact proof and selected-base files plus the archiver
frontier. A valid filesystem proof can complete before a database publication.
An advance or unavailable hint brings back the existing authenticated probe,
with a 30-second recheck even when the hint remains available and unchanged.
The claim, admission and callback still verify their own proofs.

Health distinguishes recent parked progress from an active lease. Static
authorization and lifecycle checks remain necessary. Existing active ownership
consumers continue to see an inactive lease during PARKED. A missing instance,
expired progress, arrived wake deadline, generation change or new unresolved
command cannot be presented as a healthy wait.

## Routine account valuation while parked

The account collector and execution gate keep publishing account evidence through
the canonical table. The PAPER read revision continues to advance so dashboard
publication and native receipts observe the new valuation. A separate guarded
database counter records the subset of PAPER increments caused by positive,
finite, equity-only appends to the same account on the same New York date,
within ten minutes of the prior observation. A deferred account insert trigger
classifies the publication under the PAPER revision row lock. It compares with
the latest other observation, so a writer that overlaps an intervening status or
balance change cannot publish a stale no-op decision. Appending evidence takes
no PAPER revision lock. The collector flushes this trigger immediately before
its existing final publication bracket and before upgrading its account relation
lock, preserving the transaction's lock order. The account row and any revision
increments commit together. Evidence from a transaction with an older snapshot
receives no valuation exemption.

Changes to cash, buying power, account status, account identity,
or evidence flags still advance PAPER alone. Updates, deletions, truncation and
clock or session discontinuities receive no valuation credit. Existing exact
catalog and DDL-epoch checks cover installation and observation. Historical
databases without the extension use exact PAPER equality.

Only an already released scheduler may continue its existing wait across a
PAPER advance fully accounted for by the valuation counter. It adopts the new
native witness after that proof. Initial handoff and active ownership continue
to require exact observations. This applies to the waits before market open
and close, including eligible backed retries. Source publication, control,
takeover, unresolved work and each original schedule and progress deadline keep
their existing wake behavior. A startup encountering a live foreign lease
preserves the ordinary refusal. Only proven PARKED ownership allows a bounded
deferral.
