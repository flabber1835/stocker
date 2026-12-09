# Sentinel safety CI sharding

Decision: 2026-12-09. Allow ordinary Sentinel shards a 90-minute job budget.
The December 8 integration's general-2 lane reached the 60-minute limit after
the complete source-history tests passed and while callback tests were still
passing. Source-history qualification alone took about 38 minutes as the
retained release inventory grew, exceeding its older 163-second scheduling
estimate. Keep the complete module inventory, eight ordinary workers, existing
test assertions, and exact-attempt evidence assembly. Rolling workers retain
their 60-minute limit. This changes CI execution time only.

## Decision

Build one runtime image and its disposable test lens for each exact source
commit. After that shared build, run twenty-three independent Sentinel-safety workers:
eight ordinary Sentinel shards, five rolling Sentinel shards, two current-profile
composition workers, one contention
worker, one status/memory worker, the existing warmup, automation, champion,
operator, Wealth Core, and mutation workers. Source-specific research replay
workers have been retired under [CI hardening](ci-suite-hardening.md).
The account-wide GitHub runner limit can queue workers; twenty-three is a useful
maximum, not a requirement to keep every runner busy. The protected `main`
run remains the only source for image publication. A protected main run can
reuse completed PR qualification under the exact-tree promotion contract in
[CI-certified installation](ci-certified-paper-installation.md#qualified-pr-image-promotion).
Otherwise it executes the same full partition as a pull request.

The ordinary and rolling shard planners enumerate tracked test modules from
the exact checkout. Both ordinary and rolling modules are assigned by
deterministic measured runtime weights so
the slow daily, runtime, initialization, restore, and recovery modules do not
land in one worker. Future modules enter the plan automatically. Automation,
warmup, contention, status/memory, and rolling modules remain outside the
ordinary plan. The planner must refuse an empty shard, duplicate or missing
module, unexpected module path, or changed family shard counts (eight ordinary,
five rolling). The reviewed duration
manifest binds its exact JUnit SHA-256 and producer source commit. Each family
uses longest estimated work first, stable path ties and least-loaded-lane ties.
Unmeasured future modules receive a positive 60-second estimate and enter the
plan automatically. A weight changes scheduling, never test inclusion.

The balance test compares the observed spread with a lower bound that accounts
for multiple indivisible heavy modules. For each number `k` of the largest
modules, at least `n - k` of the `n` lanes contain none of them. Their remaining
weight bounds the lightest lane from above. The largest module bounds the
heaviest lane from below. Use the strongest resulting lower bound and keep the
same general and rolling tolerances on top of it. This keeps the same test of
avoidable imbalance when a timing refresh introduces a second oversized module.

Decision: 2026-11-11. PR581's rolling-2 worker reached the 60-minute job
limit. The corresponding PR582 worker finished in 59 minutes and 30 seconds.
Use five rolling workers with the same 60-minute deadline. The unchanged
duration manifest projects a decrease in the largest rolling group from
27.07 to 22.02 minutes of testcase time and assigns rolling initialization
and runtime to separate workers. Every rolling module still runs once. The
assembler requires the fifth worker's exact-attempt evidence for certification.

Decision: 2026-10-28. Keep large test payloads out of pytest node IDs.
PR540 general-4 reached the issuer-reference oversized-response case at
08:35:38 UTC; emitting its two-megabyte automatic parameter name continued
until 09:18:38, and the worker later exhausted its 60-minute limit. Give each
invalid-response case a short explicit ID while retaining the exact payloads,
assertions, worker inventory and deadline. This is diagnostic output cleanup,
not additional qualification time or a change to the production response cap.

Decision: 2026-10-28. With six ordinary workers, PR540's general-2 worker
exceeded its 60-minute job limit after all other 38 checks passed. An earlier
general-4 worker also exhausted that limit; its full case inventory subsequently
passed local qualification. Use eight ordinary workers, keeping all modules and
the existing 60-minute deadline. Under the unchanged duration manifest, the
largest estimated group falls from 36.94 to 27.70 minutes, and ordinary groups
contain at most 70 modules rather than 93. These are scheduling estimates, not
wall-time guarantees. Keep the four rolling and two current-profile workers,
all coverage/mutation requirements, exact-attempt receipts and final inventory
union. Missing either new worker or its evidence must refuse certification.

Decision: 2026-10-27. The four ordinary workers no longer provide enough setup
margin: the current PR completed one worker in 58 minutes and another exceeded
the existing 60-minute job limit. Use six ordinary workers, retaining that
deadline. The two current-profile modules build a real 426-session, 500-stock
fixture and were receiving the one-minute default for unmeasured modules.
Give `test_current_operational_workflow.py` and
`test_current_process_recovery.py` one module-scoped worker each, retaining
their former 60-minute deadline. Exclude them from ordinary shards through
the same registry used by their selectors and receipt inventory. This changes
placement only: every test still runs once, and missing current modules,
workers or receipts remain refusals. No latency qualification is inferred from
their synthetic business clock or from a scheduling estimate.

Decision: 2026-10-10. The automation worker selects its complete module list
from the same `AUTOMATION` registry that excludes those modules from ordinary
shards. The startup-contention module belongs to that coverage worker. A
separate hard-coded workflow list must not diverge from the registry: this
previously omitted coverage tests, then ran the repaired tests twice and
prevented the final evidence union. Missing registered automation modules are
refusals. Qualification executes the actual ordinary, rolling, contention,
status, warmup and automation workflow commands together against a controlled
module inventory, requiring every module exactly once and propagating failed
workers. Duplicate/non-passing JUnit refusal and exact-attempt receipts remain
unchanged.

Closing-data notification tests also belong to the automation coverage worker:
they exercise the service's typed child-error codec and bounded quiet-retry
branches. Their complete module is registered once in `AUTOMATION`, so it is
excluded from ordinary shards. Keep the existing 100% service branch gate;
running these tests elsewhere does not contribute to that worker's coverage.

The strict backup retry and unattended reboot recovery modules also run in the
automation worker. The shared service now owns their retry decisions and the
typed backup callback protocol. Moving both modules preserves one execution
per test and keeps the 100% branch coverage requirement on the service.

Every worker runs the production code from the single built test lens without
rebuilding it. Its receipt binds the same source commit, tree, workflow run and
attempt, runtime image ID, test-lens image ID, and exact JUnit bytes. The
assembler requires all twenty-three lane receipts, merges all Sentinel JUnits with
duplicate and non-pass refusal, and re-collects the protected test-owner union
against the exact image. A missing new test, skipped test, or omitted worker
cannot produce certification evidence. A PR failure remains a refusal, and
protected publication still requires a successful exact-commit `main` run.
Reused qualification records the original PR run and attempt explicitly; skipped
main workers are never represented as newly executed tests.

The test-owner validator checks the full PR execution branch of these workflows.
It recognizes only the reviewed `qualification-source` selector and exact
`full`/`promote` conditions, validates the selector's executable command, output
binding and checkout, and projects that branch before applying the existing
complete-owner and same-attempt receipt checks. Arbitrary conditions, masked
commands, missing dependencies and cross-workflow PR evidence remain refusals.
The separate promotion policy validates reuse at main publication and on the
host; the PR projection itself grants no reuse or publication authority.

The million-row cold-seed/warmup remains one worker with its shared fixture.
Splitting it would duplicate expensive acquisition and change the scale claim.
Whether to run that scale qualification on every PR is a separate decision;
this change preserves its pre-merge gate.

## Expected effect and limits

The earlier four-worker, same-tree PR530 evidence measured ordinary testcase-time groups of
approximately 26, 15, 44 and 21 minutes. Replaying measured longest-first
assignment projects approximately 27 minutes in each ordinary group and 26 in
each rolling group. Those are projections of recorded testcase time, not a
guarantee of runner wall time. The existing warmup (roughly thirty-six to
thirty-nine minutes), shared build, and evidence assembly bound the best case.
The redundant full operator-suite build step is removed; its mandatory lane
still executes the complete owner and produces exact-attempt evidence.
CI speed is not a new
certification claim; queued runners, variable database work, or new slow tests
can extend the wall time. Failure diagnostics must name the precise shard.
