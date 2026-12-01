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

## Local evidence

The isolated Python 3.12/PostgreSQL 16 run of
`python -B -m pytest -q -p no:cacheprovider --tb=short -x
tests/sentinel/test_panel_opening_cutoff.py
tests/sentinel/test_prepared_opening_material.py` passed 108 cases in 182.72 s.
The initial lifecycle run exposed a missing `failure_detail` column in its
private simplified fixture; adding the real contract's column fixed the
fixture, without weakening the production proof.

The corresponding display run of `test_opening_display_observation.py`,
`test_dashboard_display_dimensions.py`, `test_opening_report_bell.py` and
`test_dashboard_boundary_delivery.py` passed 77 cases in 70.12 s, with one
existing Starlette/httpx deprecation warning. The final phase-label assertions
and exact-source gates are checked separately after source sealing.

A disposable container using the installed exact image and read-only,
repeatable-read production journal reproduced the old retirement result
`false` and the candidate result `true` for the successful cycle and one old
PLANNED command. The original observation remained
`2026-12-01T14:32:35.209229Z`; its existing idle boundary remained 21:00 UTC.
No journal, control, account or review record was changed.

The broker-free cProfile comparison used the exact installed source and
retained inputs, 0.5 CPU, 1400 MiB and read-only database transactions. The
cold proof took 114.518 s, received 251,136,512 bytes and peaked at 475,084 KiB
RSS. A private, authenticated copy of the existing prepared material reduced
this to 18.191 s, 1,675,892 bytes and 247,944 KiB. The warm run included 10.183 s
at scan admission. Canonical content scanning was absent from its profile;
fresh current readiness, source, account and ownership checks remained.
The copied cache must retain its original private UID/mode; an initial
ownership mismatch correctly fell back to the full scan. Temporary copies
were removed. These measurements demonstrate the existing handoff's value;
they neither establish a full candidate gateway SLA nor change the installed
release. The scheduler regression proves deferred work can reach that path.

The final complete-package source gate, December 1 handover falsifiers,
existing installation/retirement predecessor tests and phase-label cases passed
48 tests in 68.09 s. The command was:

```text
python -B -m pytest -q -p no:cacheprovider --tb=short -x
tests/sentinel/test_transition_registry.py::test_current_full_refactor_seal_preserves_exact_baseline_and_refuses_unknown_bytes
tests/sentinel/test_dec01_opening_source_handover.py
tests/sentinel/test_install_resource_source_handover.py
tests/sentinel/test_retirement_renewal_source_handover.py
tests/sentinel/test_dashboard_display_dimensions.py::test_signed_opening_boundary_shows_checking_without_current_plan_or_machine_readiness
```
