# December 1 deferred financial-observer handoff

Decision, 2026-12-01, before implementation. During the close recovery the
SHADOW observer yielded to a real foreground writer. Its original five-minute
queue window elapsed while it was legitimately DEFERRED under its original
ten-minute total attempt boundary. On resumption the current subject had
changed. The fast successor inherited the already elapsed initial queue clock,
which produced `TRANSPORT_TIMEOUT` in phase `QUEUE` at 22:42:38Z. A later
independent check verified the current book at 22:43:58Z. This explains the
temporary red reporting interval after canonical recovery; it is separate from
the short unavailable-proof blue state at the exchange close.

An exact foreground-yield continuation has already passed initial resource
admission and may re-enter the existing FIFO until the original total boundary.
If its post-admission subject read discovers a new subject, transfer that same
remaining continuation permission to the coalesced successor. Its queue cap is
the original total attempt boundary, never a newly calculated lifetime. Carry
the remaining work allowance after subtracting completed child work. Preserve
the original total monotonic/UTC deadlines and supersession interval. A further
subject change cannot replenish any of these budgets.

Ordinary never-started queued checks retain their original five-minute queue
cap. This exception requires the exact already DEFERRED continuation, not an
exception message, a busy slot, a changed subject alone, or a generic transport
failure. Recheck owner, subject and both clock high-water marks after FIFO
admission and before spawning. Expired total/work/supersession budgets, stopped
owners, unreadable identity and known negative or uncommitted failed attempts
retain their refusals. A changed subject supplies no current proof until its
independent check succeeds. Do not renew signed proof expiry or producer clocks.

Use explicit immutable internal handoff fields rather than an extended positional
tuple. Qualify a yield past the initial queue cap, changed-subject resumption,
repeated changes, remaining-work exhaustion and total/owner/clock refusal. The
pre-repair regression must reproduce the actual queued timeout; executed
falsifiers must detect loss of the continuation permission and replenished work.
Retain the ordinary queue-bound falsifiers and shared physical-memory admission.

This changes only display-observer scheduling. Preserve the current complete
release inventories, including main `e6a0cfb423c1e1e60afe194d3865c40df98450bc`,
and qualify the exact new source edge. The canonical book, controller, execution,
account binding, command journal, PAPER financial authority, backup policy,
explicit UNKNOWN outcomes and long-only/unlevered guards remain unchanged.
The exact-head required CI must pass before authorized merge and backed full
PAPER installation. Keep the running recovered application until that release
is qualified; combine delivery with the already merged classification repair.

## Qualification

The regression failed on independently fetched main `e6a0cfb`: its replacement
attempt ended at 00:15:40 instead of the original 00:10:00 fixture boundary.
The repaired cohort passed **263 tests in 229.75 seconds** on Python 3.12/Linux,
with real private PostgreSQL, one CPU, 1 GiB memory, no swap, no external network
and no production-state mount:

```text
python -m pytest -q -p no:cacheprovider --tb=short -x
tests/sentinel/test_deferred_subject_handoff.py
tests/sentinel/test_deferred_source_handover.py
tests/sentinel/test_verifier_foreground_yield.py
tests/sentinel/test_verifier_queue_wakeup.py
tests/sentinel/test_panel_authority_reader.py
tests/sentinel/test_observer_failure_diagnostics.py
tests/sentinel/test_panel_read_unavailability.py
tests/sentinel/test_close_openfigi_source_handover.py
tests/sentinel/test_transition_registry.py::test_current_full_refactor_seal_preserves_exact_baseline_and_refuses_unknown_bytes
```

Executed falsifiers detect removal of the deferred continuation permission and
replenishment of spent work. Ordinary queue, ownership, clock, negative-result,
shared-memory and failed-attempt guards retain their existing falsifiers. A
Windows smoke cohort passed 16 pure observer cases; a broader Windows run hit
the Linux-only PostgreSQL fixture's unavailable `os.geteuid`, then the complete
cohort above passed on Linux. The failed Windows run is not a passing cohort.

Syntax checks passed for the five edited Python/test files, and `git diff
--check` passed. The independent source-sealing check authenticated all 540
runtime modules and tested an altered digest at every module. The complete
candidate closure is
`c6469d7b2c910f2719dca2075f3b8eb2cd4d4a20088604f5304189512764407f`;
the retained main closure is
`725e93217854edf9c9a9ffc80da345369305771ccf8993173401fc6dc73d0484`.
The economic manifest, manifest reader and historical retirement profile remain
byte-identical to the independently fetched base.
