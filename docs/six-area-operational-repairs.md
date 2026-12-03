# Six-area operational root-cause repairs

Decision before implementation, 2026-12-03 UTC. Independently fetched main is
`53780fbdb64dc6ef0907d9739784105c4d2fa57b`. The read-only six-area audit reproduced
three defects and identified adjacent admission and teardown qualification gaps.
Deliver repairs through a qualified PR. Installation and activation are separate.
Keep PAPER-only authority, the canonical book and command journal, explicit
UNKNOWN outcomes, long-only/unlevered guards and REQUIRED_V1 durability intact.
The protected backtest and economic strategy are outside this change.

## Dashboard and shared database transactions

An optional SHADOW readiness hint can execute SQL in the verifier's coherent
read transaction. Catching its timeout without a savepoint leaves PostgreSQL in
an aborted transaction; the next reservation query fails before ordinary
verification starts. Isolate optional probe SQL in a nested transaction/savepoint
and catch outside that scope. Preserve the outer snapshot and session ownership.
An unavailable optional hint must not suppress an ordinary scan or turn into a
positive readiness claim. Keep mandatory reservation/publication errors visible.
Audit adjacent caught SQL probes for the same transaction poisoning pattern.
Use real private PostgreSQL cancellation and rollback cases, not only a Python
exception or an SQL-free stub. Falsify the savepoint guard.

## Optional resource experiments

Saving a report is fallible and cannot be a prerequisite for cleanup. Always
attempt cleanup of the experiment's exact owned containers, volumes and network
after any primary failure or report-write failure. Preserve the primary failure,
record secondary report/cleanup failures where possible, and never return PASS
after either. Do not remove another run's resources. Qualify failure before and
after each creation boundary, interrupted work, unwritable/full report storage,
cleanup failures and simultaneous errors with fake Docker calls.

The acquisition resource runner is another optional workload launcher. Admit each
new database, provider and worker container with a fresh Linux and, under WSL,
Windows physical-memory observation and the existing one-GiB reserve plus that
container's finite requested ceiling. Missing observations refuse new work.
Earlier PASS samples cannot authorize a later launch. Cleanup must run even when
admission refuses after some resources were created. This is additional-work
admission, not a whole-machine reservation or authority to stop production,
reclaim global caches or touch unrelated processes. Keep per-container synthetic
capacity measurements distinct from continuous whole-host qualification.

## External contradiction identity

Keep the original native observations immutable and independently timed. Compare
terminal contradictions using their account/order/activity identities and
meaningful typed financial facts, rather than incidental wire spelling. Equivalent
finite quantities, execution prices and equivalent UTC instants must not create
new cases. Preserve average-price reported precision because it determines the
valid comparison interval; changed economics, postings, replacements, account,
activity identity or relevant precision must still create distinct cases.
The semantic identity is versioned separately from existing comparison rows; do
not rewrite their original refusal records. Require the complete current typed
order/native-fill shape, exact permanent/native instrument IDs, side, command
key and native activity ID; reject malformed or duplicate activity evidence.
Normalize only finite Decimal facts and aware instants, retaining the average's
Decimal exponent as well as value. Include order terms, requested amount,
submitted/execution times, native posted cash and every replacement relationship.
Bind exact lookup account identities and client key to the observation. A
matching order in the ordinary observation must agree on these same typed facts.
Ignore only the already-retained raw payload dictionaries in comparison identity.
Retain raw evidence for audit and refusals without using incidental raw formatting
to renew contradiction tracking. Exact partial-fill/replay/cash accounting and
UNKNOWN semantics remain unchanged. Qualify equivalent encodings, real economic
changes, independent/nonindependent read times, malformed evidence, rounding
boundaries, and restart persistence. Falsify representation and identity guards.

## Scheduling, restart and prewarm teardown

The audit found no new confirmed scheduling or leadership defect. Preserve
nonblocking cancellation of the read-only prewarm child: the due financial path
must not wait indefinitely for process or backend teardown. Qualify a delayed
reader/backend exit at the original due boundary with real process/private
PostgreSQL ownership, bounded foreground admission, no second prewarm owner,
unchanged cutoff and no duplicate command. If that exposes a defect, document
its specific repair before changing runtime behavior. Do not weaken leases,
calendar rules, transport fences or original callback deadlines to pass tests.

## Evidence and delivery

Run targeted Python 3.12 tests and private PostgreSQL/process checks in one
bounded, freshly admitted disposable test container at a time. Keep real broker
and production state out of fixtures. Record exact selectors, results and
guard-removal failures. Broaden checks across adjacent open/close, dashboard,
recovery, provider, host compatibility and delivery paths without running the
protected backtest or unrelated Wealth Core tests. Preserve historical source
pins and extend the complete operational source closure with an authenticated
predecessor edge; do not repin economic fixtures. Required CI must pass before
reporting the PR validated. No merge or installation is implied by this change.

## Separate manual current-session evidence

Decision before implementation, 2026-12-03 UTC. A local 512-MiB whole-worker
attempt exited 137 before JUnit; intermittent Windows headroom also refuses
additional local containers. Retain both facts without PASS. Finish this
separate generated-functional evidence through an explicit `current-session`
dispatch of the existing production-composition workflow, using the same
registered MANUAL_ONLY owner and exact selector. Preserve its existing jobs
and promotion success contract; select a manual-only matrix campaign rather
than adding an ordinarily skipped job. Keep normal PR/GO qualification intact.
The source/head-bound, network-isolated two-GiB test lens requires fresh shared
host admission, actual session eligibility and exactly one passing JUnit case.
Retain scoped NONE evidence and native cleanup ownership. Full limits and the
decision are in [current-session scope](ci-session-qualification-scope.md).
This is neither a new installation gate nor opening-timing/native-broker proof.
