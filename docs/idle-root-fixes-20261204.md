# Idle read work and publication boundaries

Decision before implementation, December 4, 2026. Verified base:
`2cb54c540d230a908a8b015bf0154db7e56f04f2`. The owner requested root-cause
repairs, adjacent-path qualification and one PR monitored until CI passes.
Merge and installation are explicitly excluded. PAPER financial authority,
canonical history, UNKNOWN outcomes, execution guards, REQUIRED_V1 durability
and the protected backtest remain unchanged.

## Evidence and scope

The installed-release observation ran 06:45:14–07:00:17 UTC, with 31 samples.
Every sample was current, green and WAITING_OPEN under the same leader/fence.
Average combined container CPU was 0.45 core. No restart, OOM, deadlock or
financial plan/command/fill transition was recorded. This is idle evidence,
not opening or closing qualification.

The findings require different dispositions:

* The idle cycle witness repeatedly joins a small selected lineage against the
  complete event relation. Existing indexes do not oblige that join to use a
  bounded per-cycle path. The trace recorded 1,354 sequential cycle-event scans
  and 2,708,000 row visits. Checkpoint inventories also repeat, but their complete
  independently fresh coverage is an intentional integrity boundary.
* Two receipt-lock serialization conflicts occurred when late FOR SHARE locks
  encountered rows renewed after a repeatable-read observation began. Subsequent
  owner-row conflicts showed the same distinction between a coherent read and
  a mutable publication fence. Existing retries safely refused stale views;
  they also discarded already collected work.
* Shadow preflight and operational advance issue explicit BEGIN READ ONLY on
  ordinary non-autocommit psycopg connections. The driver already starts that
  transaction, producing the observed redundant-BEGIN warning.
* One equity-only account update caused a five-second PAPER read. Its actual
  SCHEDULED_WITH_HISTORY classification is excluded by the existing completed-
  outcome reuse predicate. This is current policy, not a failed implementation
  of that predicate.
* PostgreSQL's 1 GiB memory.max counter advanced 400 without OOM. Its working
  memory fell after reclaim; this is not evidence of a leak. Repeated reads and
  normal cache/retention traffic must be measured before proposing more memory.

## Selected changes

Use the existing (cycle_id, seq) index through a bounded lateral event inventory
for the selected lineage. Collect at most 257 ordered event versions in total,
including the existing genesis prohibition. The public witness remains absent
at more than 32 lineage members or 256 events, or for every existing physical,
clock, ownership, generation and special-recovery refusal. Compare actual results
with the pre-change query and inspect the real PostgreSQL access plan. Do not
replace independent history validation with a revision-only success cache.

Separate the publisher's coherent repeatable-read observation from its short
repeatable-read commit fence. End the read transaction before acquiring mutable
owner/input locks. The owner lock is the fresh transaction's first snapshot read;
all scoped receipt/diagnostic writers already lock that same owner first. Under
those same existing locks, recapture and compare the
exact context, native subjects, financial receipt versions and diagnostic receipt
versions before reviewing or publishing. A changed input is SUPERSEDED; missing,
replaced or expired ownership refuses. Reuse no ReadFrame or transaction-bound
facts after rollback. Preserve original composition/evidence expiries, publication
and ACK atomicity, fresh negatives, existing lock ordering, bounded lock waits
and explicit commit uncertainty. Negative publication uses the same short fenced
write principle. No authority or broker operation consumes these display facts.
An unchanged owner may renew its lease during collection without discarding the
candidate, but the original candidate/owner expiry still caps the final result.
An update racing the first lock can still supersede safely under existing bounded
retry; no retry renews collection deadlines. Read-committed source capture is
deliberately excluded because it would mix independently changing facts.

Enter shadow read-only transactions according to the connection's actual
autocommit mode: an explicit BEGIN for autocommit, a SET TRANSACTION for an
ordinary implicit transaction. Preserve ownership of rollback/close and prove
that the executed transaction is genuinely read-only, with notice detection.

Extend valuation-only observation reuse to the precisely bounded scheduled
PAPER classifications after their original schedule proof has completed. Keep
the historical warning and pending financial meaning. Require the original
non-future observation and pre-open expiry, unchanged SHADOW/plan/control/source
scope, the existing exact account-edge/counter proof, and every existing refusal
for changed cash, flags, orders, source, generation, schema and physical versions.
Never reuse across the opening boundary or refresh original proof clocks. This
changes only observation work; it cannot turn scheduled history into completed
PAPER reconciliation or execution permission.

Keep resource ceilings, current whole-host admission, the verifier's finite FIFO
slot, periodic independent verification, the 30-second authority/checkpoint
checks and useful retention. The 23,552 observed cleanup deletions were progress,
not repeated planning. No production instrumentation, extension, setting,
container, source or control mutation is part of development qualification.

## Qualification gates

Use private PostgreSQL and blocked broker transport. Add independently retained
SQL/result counterparts, real two-connection publication races, physical/clock/
scope escape falsifiers, a notice-sensitive read-only startup test, and scheduled
valuation reuse tests that fail when any new guard is omitted. Cover negative
receipts, owner replacement/expiry, diagnostic-only updates, commit failure,
close/open transitions, queue/deadline preservation, idle/health/retention and
legacy autocommit callers. Retain existing execution and historical source
counterparts. Run the actual economic-identity gate before accepting any source
optimization; never re-pin an economic golden or historical witness.

Measure relevant private query and memory work under admitted existing ceilings;
do not run production experiments or infer an end-to-end speedup from row counts.
Record actual commands, results, limits and any rejected proposal here and in the
PR. Required exact-head CI must pass before this task is handed off. No merge or
installation follows it.

## Measured qualification

The notice-sensitive private PostgreSQL test reproduced SQLSTATE 25001 on both
ordinary psycopg entry paths before the change. Both paths now pass in ordinary
and autocommit modes, including an executed read-only write refusal.

The differential query test uses the independently retained original function
from the verified base. With 2,000 and 20,000 unrelated events, actual PostgreSQL
EXPLAIN ANALYZE returned identical witness bytes and reduced selected event-row
work from 32 to 16. Both private plans used the existing index. A GET/read-only,
EXPLAIN-only check against the installed database also selected two bitmap heap
scans before and one after (estimated 1,700 events, 108 pages). This attributes
duplicate event work; it does not attribute every observed sequential scan to
this query or establish an end-to-end CPU reduction. The cycle-history readers,
independent checkpoint inventories and useful cleanup retain their full proofs.

Main qualification reuses the existing local test image in one network-disabled,
read-only container, with private PostgreSQL in tmpfs: 768 MiB memory, 768 MiB
memory-plus-swap, one CPU and 192 PIDs. No production volumes, broker transport
or credentials are mounted. Initial private-suite peak was 314.6 MiB with zero
memory.max/OOM events. The full local qualification lifetime peaked at 751.7 MiB,
still below 768 MiB, with zero memory.max, OOM or OOM-kill events. This includes
large historical-source falsifier workloads, not a production memory benchmark.

The exact economic identity remains
`72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6`.
The next source seal retains all 135 earlier source inventories unchanged and
adds the verified installed base, with no new production module or authority.

## Completed local checks and CI handoff

The focused final command passed **70 tests** in 76.79 seconds. It includes the
query oracle and bounds, real two-connection races, coherent native-write
concurrency, scheduled account rebinding (including real rows with no as_of),
original expiry caps, ACK during collection, before/after commit transport loss,
and executed omission falsifiers. The two warnings concern JUnit measurement
properties. The independent nine-case commit/clock/transaction subset also passed.

```sh
python -m pytest \
  tests/sentinel/test_idle_root_fixes.py \
  tests/sentinel/test_idle_publication_fence.py \
  tests/sentinel/test_idle_scheduled_observation.py \
  tests/sentinel/test_idle_root_source_handover.py \
  tests/sentinel/test_idle_commit_boundary.py \
  -q -p no:cacheprovider --disable-warnings --maxfail=3 --tb=short \
  --junitxml=/tmp/idle-root-final-targeted.xml
```

The broader adjacent-path command below reached **1,081 passed, zero failures**
in 1,948.35 seconds before an intentional interrupt during the remaining generic
source-history matrix. Every earlier selected domain module completed. That
remaining matrix is covered by full CI; it is not reported as a completed local
suite. A still earlier pre-seal run stopped intentionally at 290 passed. Avoid
adding these counts together as distinct tests.

```sh
python -m pytest \
  tests/sentinel/test_idle_root_fixes.py \
  tests/sentinel/test_idle_publication_fence.py \
  tests/sentinel/test_idle_scheduled_observation.py \
  tests/sentinel/test_idle_root_source_handover.py \
  tests/sentinel/test_operational_projection_service.py \
  tests/sentinel/test_operational_projection_runtime.py \
  tests/sentinel/test_operational_read_projection.py \
  tests/sentinel/test_operational_snapshot.py \
  tests/sentinel/test_operational_coherence.py \
  tests/sentinel/test_opening_publication_isolation.py \
  tests/sentinel/test_dashboard_dependency_handoff.py \
  tests/sentinel/test_dec03_close_operational_repairs.py \
  tests/sentinel/test_close_projection_coherence.py \
  tests/sentinel/test_close_projection_ownership.py \
  tests/sentinel/test_verifier_queue_wakeup.py \
  tests/sentinel/test_idle_leader_progress.py \
  tests/sentinel/test_market_boundary_postgres.py \
  tests/sentinel/test_market_boundary_consolidation.py \
  tests/sentinel/test_shadow_service.py \
  tests/sentinel/test_shadow_native_probe.py \
  tests/sentinel/test_shadow_reusable_probe.py \
  tests/sentinel/test_shadow_drain_polling.py \
  tests/sentinel/test_shadow_retention_ownership.py \
  tests/sentinel/test_bounded_retention_progress.py \
  tests/sentinel/test_operational_collection_liveness.py \
  tests/sentinel/test_operational_projection_worker.py \
  tests/sentinel/test_compact_source_history.py \
  tests/sentinel/test_url_selected_source_basis.py \
  tests/sentinel/test_six_area_source_handover.py \
  -q -p no:cacheprovider --disable-warnings --maxfail=3 --tb=short \
  --junitxml=/tmp/idle-root-qualified.xml
```

Test ownership validation passed with no unowned or incident-named additions:

```sh
python tools/validate_test_responsibility.py \
  --base 2cb54c540d230a908a8b015bf0154db7e56f04f2 \
  --output C:/GitHub/stocker/.codex-tmp/shared-recovery/idle-root-fixes-20261204/test-responsibility.json
git diff --check 2cb54c540d230a908a8b015bf0154db7e56f04f2 HEAD
```

CI caught CRLF line endings in the independently retained test counterpart. Only
line endings were normalized; its Python AST and original query are unchanged.
A new deliberate-break test also needed its live module globals so fixture
stubs remained effective; its corrected executed falsifier passes. Neither
correction changes production source or requires another source seal. Final
exact-head CI results and links belong to PR 671. No merge or installation is
authorized by this qualification.

CI's adjacent installer-adapter suite also pinned the former BEGIN statement
on a connection without autocommit. Its fake connection now declares its actual
mode, and the same market-hours, pre-open and weekend matrix covers both modes.
Provider verification, rollback/close order, narrowed environments and financial
advance/worker-start tripwires remain asserted. This is a test update restoring
the documented transaction contract, with no installer or production-source edit.

The follow-up passed **45 tests** in 16.36 seconds. It used the same existing
image, a freshly admitted 512 MiB/one-CPU isolated container, and explicit
`SENTINEL_REPO_ROOT=/workspace` so installer imports selected the mounted current
scripts. The first container had already been retired. Peak was 184.7 MiB, with
zero memory.max/OOM/OOM-kill events; the follow-up automatically retired too.
All Docker/install subprocesses in the adapter fixture are intercepted; no actual
installation is performed. Effective inner command:

```sh
SENTINEL_REPO_ROOT=/workspace python -m pytest \
  tests/sentinel/test_install_reviewed_command_environment.py \
  tests/sentinel/test_idle_root_fixes.py \
  -q -p no:cacheprovider --disable-warnings --maxfail=3 --tb=short \
  --junitxml=/evidence/idle-installer.xml
```

The complete CI run subsequently found one remaining legacy shadow SQL adapter
that recognized only BEGIN READ ONLY. Its model now recognizes exactly the two
supported read-only statements and declares autocommit explicitly. Recovery of
genesis/trailing candidates and permanent refusal at the following open cover
both modes. Positive/negative SQL-model checks and an executed whitelist omission
falsifier still reject read-write and unmodeled transaction commands. The real
PostgreSQL tripwire remains the independent proof of actual read-only execution.

The complete adjacent shadow suite passed **178 tests** in 29.31 seconds:

```sh
SENTINEL_REPO_ROOT=/workspace python -m pytest \
  tests/sentinel/test_shadow_observation.py \
  tests/sentinel/test_shadow_service.py \
  tests/sentinel/test_idle_root_fixes.py \
  tests/sentinel/test_install_reviewed_command_environment.py \
  -q -p no:cacheprovider --disable-warnings --maxfail=3 --tb=short \
  --junitxml=/evidence/idle-shadow-adjacent.xml
```

The adapter's direct consumers also passed **91 tests** in 45.05 seconds:

```sh
SENTINEL_REPO_ROOT=/workspace python -m pytest \
  tests/sentinel/test_rolling_reader.py \
  tests/sentinel/test_shadow_history_availability.py \
  tests/v5/test_shadow_publication_identity.py \
  -q -p no:cacheprovider --disable-warnings --maxfail=3 --tb=short \
  --junitxml=/evidence/idle-shadow-consumers.xml
```

These sequential, freshly admitted follow-ups each used 512 MiB/one CPU and
automatically retired, peaking at 191.3 and 233.0 MiB respectively with zero
memory.max/OOM/OOM-kill events. No production source, financial authority,
source seal or economic fixture changed for these test-adapter corrections.
