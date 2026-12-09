# Sentinel idle scheduling

The owner approved a redesign and a qualified local PAPER installation before PR delivery. The verified base is `5fcde6074c6838f96bd277217a3f1d97eb8ef084` and the installed predecessor is `9dfd52d1422b10e4a197a237bf6fd30b1853cd9d`. The predecessor averaged 3.21% busy CPU across 16 WSL logical processors and 157 SQL executions per second in a quiet sample with query logging off. The verifier, automation and alerts accounted for about 95% of application SQL in the matched trace.

Each service owns the schedule for its own work. Liveness updates prove local progress. Durable dependency changes and original deadlines drive heavier work. Before the next local qualification, document the dependency coverage and conservative fallback for each service. Current deadlines and fresh admission decisions continue to apply at the financial action boundary. Restart, failed or changed evidence and expired deadlines reenter the ordinary path. Deployment uses the backed local PAPER coordinator and its exact-image, backup and restore gates. The strategy, canonical book, command journal and broker-facing execution ownership remain protected.

## Concurrency acceptance

The acceptance criterion is correct coordination through competing, delayed or interrupted work. Low idle CPU is an expected consequence and a separate measurement. An acceptable CPU result cannot excuse missed work, ambiguous ownership, late safety reactions, or a workaround for a race in the normal route.

- Automation owns the next business action and the live lease. A wake hint can shorten the wait. The current fenced tick must still qualify a due action on the authoritative state. On reconnect or restart, reconstruct pending work from the durable journal and deadlines.
- Shadow owns source publication. Verification consumes committed input identity and owns its verified result. Display consumes bounded facts with their original dates. A newer positive result or a heartbeat cannot extend the life of an earlier observation.
- Alerts consume committed outbox work. Only the existing fenced claim and receipt can establish delivery state. An empty probe, a failed transport and an expired claim each have different consequences.
- A timer, callback, process event or database notification only schedules a reread. Lost, duplicate and early wakes must be safe. Preserve bounded fallback checks, action deadlines and fencing. Complete initialization and reconcile durable state before waiting for a future wake.
- Keep observation snapshots finite. Release database transactions and ownership unrelated to the next operation before waiting or calling an external service. Keep working or unresolved orders in the active or recovery path.

Test changes between observation and use, lease replacement, database failure and reconnect, stop and restart, expired deadlines, clock regression, and the storage commits that mind these transitions. Watch for false green status across expiry and lost work at a task handoff. The opening and closing paths use the same ownership principles. Their full live timing and race qualification are separate from an idle rollout.

The concrete implementation and limits for this candidate are documented in [automation waits](idle-redesign-automation.md), [display composition](idle-display-composition.md) and [alert dispatch](idle-alert-dispatch.md).

## Execution collector timing

The existing collector owns all three GET-only job schedules. Keep one due time per job and the existing priority when two jobs become due together. Wait for the earliest enabled job or the next process heartbeat, whichever comes first. Keep a two-second pause between sweeps when a bounded job has already overrun its next due time. This prevents immediate repeat on a slow dependency and gives other due jobs a chance to run. The heartbeat wait is capped at five seconds. None of these timers answers whether an order filled or authorizes any broker operation. The observed job results, separate worker deadlines, account brackets, and receipt ownership keep their current roles.

Test the dispatcher loop with a fixed clock. An upcoming job should wake the collector earlier than its liveness deadline, a long idle interval should take the liveness wake, and an overrun should use the retry pause. Keep the existing active collection and diagnostic isolation tests.

## Shadow publisher

When a bounded worker succeeds with a new positive readiness result over the same complete scheduling witness, the supervisor may defer another full worker. It currently replays after ten minutes. In operational source mode, allow at most one hour from the original worker start outside the opening boundary. Use the existing read-only witness, including signed projection, full native row identity and DDL/database binding. Use the configured fallback polling interval throughout. Pin both the wall and monotonic bounds to the original attempt. No observation can restart either clock.

At the ten-minute boundary compare the full scheduling witness before continuing. Wake for the earliest of one hour, the start of the next opening preparation interval (ten minutes before exchange open), the original causal readiness expiry and the acquisition deadline. The existing opening overlap rule still applies inside its original interval. An unreadable or changed witness, clock reversal, incomplete acquisition calendar, newly due action or supervisor restart returns control to the ordinary worker path. The maintained result remains subject to every native read-side and execution-time validation. The scheduling witness grants no trading authority.

While waiting between workers, run the existing isolated heartbeat publisher at most once every three seconds. Keep checking the worker-wake, backup, retention and stop conditions at their existing cadence. Keep immediate heartbeats at worker handoff and the active-worker heartbeat cadence. Three seconds is below the shortest deployed health expiry and retains timely drain acknowledgement. A heartbeat remains a main-loop observation with the same bounded dependency isolation and failure handling. Retention and REQUIRED_V1 backup policy keep their separate admission and deadlines.

## Measurement and qualification

Use private route, clock, dependency-change, restart and failure falsifiers. Compare matched quiet windows with query-duration logging off and avoid overlapping an ordinary scheduled job. Report the rolling two-minute whole-WSL CPU, executor and database counters, SQL and transaction rate, and host and guest memory separately. Report scheduled full-work samples separately when replay cadence changes. Quiet WSL CPU of 0.2–0.3%, with 0.5% as the earlier budget, and fewer than 10 SQL executions per second are performance targets. Verify health, canonical state, ownership, current PAPER control, PostgreSQL identity and logging configuration after the local handoff.
