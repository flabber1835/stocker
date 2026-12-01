# December 1 opening corrections

Decision, 2026-12-01, before implementation. The installed `8c99a398c611`
opening completed successfully without orders. Monitoring found nine brief blue
display handoffs, a false shadow health failure after a successful child exit,
and a broker row that expired ten minutes after completion. The gateway took
97.156 seconds; the shadow proof accounted for 37.952 seconds. No restart, OOM,
database deadlock or actual broker mismatch was observed. Retained evidence is
the December 1 opening monitor, not a new financial observation.

## Retired command display lifetime

An old BUY restored to PLANNED before transport remains in the immutable
journal. Its superseded cutoff cycle and absence from native evidence already
prove retirement for the next WAITING_OPEN display. That exemption currently
disappears when the new cycle succeeds, incorrectly selecting the ten-minute
active-command deadline instead of the existing idle observation deadline.

Add a display-only completed-cycle proof. Require the current bound plan,
enabled PASS control and exact account ownership; a successful, nonhistorical
cycle without a failure; its original clean observation inside its execution
interval; and the exact latest complete RUNNING observation, no earlier than
that clean observation and no later than the read clock. Their positions must
agree. Reuse the existing whole-global-set retirement proof, successor lineage,
cutoff diagnostics, native absence and exact never-transported event chain.
Any fill, current command, uncertain outcome or broken binding withdraws the
exemption. Preserve the original idle deadline and observation time. Do not
change the collector's WAITING_OPEN contract or execution permission.

## Child outcome acknowledgement

The supervisor may observe a child exit up to one poll after the health helper
does. An unmatched pending marker is therefore sampled twice before declaring
an abandoned outcome. Wait at most 1.25 seconds inside the existing three-second
health helper budget, checking for the critical latch throughout. Healthy is
possible only after the pending marker is acknowledged or a live worker is
independently matched, followed by the normal heartbeat and financial checks.
Persistent, malformed or legacy pending markers still fail. A critical latch
fails immediately. Waiting neither clears markers nor renews status, financial
authority, worker deadlines or supervisor ownership.

## Qualification boundaries

Use private PostgreSQL lifecycle regressions and actual child processes for the
exit handoff. Execute guard-omission falsifiers. Attribute performance with a
bounded read-only production-input profiler before choosing another work-reuse
boundary. The measured raw checkpoint cache is within its existing 64 MiB
budget and already reads each cursor only once per proof; increasing that budget
is not selected. Record further display and performance decisions here before
implementing them. PAPER stays the only permitted broker mode; canonical state,
UNKNOWN handling, guards and protected backtests retain their authority.

## Prewarm resource deferral

The retained automation log records `opening prewarm incomplete:
DiscretionaryScanDeferred` at 03:04:52 UTC. The scheduler marks its single
process-wide attempt before spawning and never retries that resource deferral.
A bounded read-only profile confirms that the resulting cold proof receives
251 MB, chiefly from checking all 1.6 million normalized bars. Existing prepared
material already supports exact witnessed reuse; change its scheduling, not
the integrity proof, economic identity, cache bounds or broker guards.

Give the child a distinct resource-deferral exit code. Reap it, then allow
another attempt after a one-minute cooldown while the same leader has proved
an idle WAITING_OPEN cycle more than three minutes before execution. Record
attempt identity per cycle, plan and control generation so subsequent days and
newly authorized plans are eligible. A completed proof or substantive failure
is not repeatedly retried. A spawn failure also backs off. Keep one child at a
time, discretionary scan admission, parent-death handling, the original alarm,
and cancellation before any foreground callback. No wait or proof is moved
into a due execution callback. An unavailable handoff still uses the original
complete foreground verifier.

## Opening display handoff

The clock label expires at the actual market open and again at the scheduled
execution start. Those clock changes do not themselves prove a financial
failure. The bell handoff already checks current ownership, schedule, original
row bounds and an independently refreshed native receipt. It additionally
requires that receipt's time to equal the saved broker row's time. A newer
receipt for the same exact clean anchor unnecessarily withdraws the older,
still-unexpired display. Admit a same-anchor receipt no earlier than that row
and no later than the current database clock. Preserve every original clock
and the existing thirty-second display bound. A receipt from another anchor,
a missing receipt, actual execution, a stale row or any negative still refuses.

At execution and during input changes the prior financial proof must sometimes
withdraw until current verification publishes. Retain that checking state and
its strict-machine/acknowledgement withdrawal. Explain the specific phase in
the human label (market-open schedule, execution due, or recorded evidence
refresh), rather than presenting every handoff as the same unexplained status.
No old positive is made current by changing the label or color.

## Complete release source handover

Before generating the release seal, preserve the independently verified main
`8c99a398c611d55bf61f79b1454ea7aeb2f8ed3a` inventory: 540 Python modules,
closure `09ed636ab71dd74d1f1af459df15d6119b3138749f480e6a768f6a6998d67bc5`.
Use the existing `sentinel_source_history.py seal` serializer to append that
exact predecessor and qualify the complete candidate. Preserve every earlier
inventory and all economic implementation bytes and witnesses. The source
handover grants no financial authority. Missing, extra, substituted or partial
candidate source must still refuse, including changes to each repaired module.
