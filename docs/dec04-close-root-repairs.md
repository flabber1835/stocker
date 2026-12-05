# December 4 close trace: publication and observation boundaries

Decision before implementation, December 4, 2026. The owner requests a comprehensive root-cause audit, adjacent-path repairs and one qualified PR. Independently verified base: `e4ce75c6ea405d54bec7baf9171a5399c5bc0959` (`flabber1835/stocker:main`). Development uses a sparse linked checkout and the existing shared object store. Publication does not authorize merge, installation, acknowledgement or a new financial activation.

## Evidence and root-cause qualification

The retained read-only capture checked the dashboard at 20:30:12 UTC, continuously sampled resources from 20:32:37, and ended at 21:31:06. It recorded one source job/publication (36), one PREPARING/PLAN_READY transition and WAITING_OPEN at 21:18:51. All seven containers retained their identities and remained healthy, without OOM or deadlock. Resource sampling has an initial gap; table counters cannot attribute a specific statement. The observed 0.49 idle cores and 1.52 cycle-event sequential scans/second do not demonstrate an end-to-end speedup. Do not relabel intentional independent integrity reads or PostgreSQL file-cache reclaim as defects.

Four mechanisms require real PostgreSQL regressions, rather than more mocked success rows:

* A source pin refusal at 21:00:18 sent an AUTOMATION_RETRY_SCHEDULED push. The cycle advanced at 21:00:41. The signed failure had no closing_data_wait marker. The trace sampled an exclusive corpus waiter behind an existing reader. The explanatory query currently recognizes only an already-granted writer tied to the job row's transaction; the queue protocol deliberately releases that job row before waiting. Qualify the actual queue interleaving and preserve warnings for unknown contention.
* Two receipt-lock and six owner-lock serialization conflicts occurred. A repeatable-read row-lock SELECT creates its snapshot before it finishes waiting. A diagnostic writer can lock the owner without changing its tuple, then change a receipt: the later owner lock succeeds but its receipt snapshot is old. A concurrent owner renewal produces the corresponding first-owner-lock conflict. A fresh transaction alone does not remove either race.
* Four redundant-BEGIN notices remain. The source-publication proof and CLI shadow-status helpers still explicitly BEGIN on ordinary implicit-transaction connections. Audit all executable transaction starts, including already-repaired shadow and retention callers and both supported driver modes.
* At 21:16:15, the signed feed view failed with FEED_BOUND_VERDICT_PENDING; it recovered at 21:16:26. The handoff stopped at ATTEMPT with a deferred predecessor subject while the canonical close changed the current subject. Existing rollover classification accepts an in-flight RUNNING predecessor, but excludes its typed foreground-DEFERRED counterpart. The capture did not retain every predecessor supersession field; qualify legal parent-produced sequences and refuse unproved arbitrary subject substitution.

## Selected changes

### Read-only entry

Put the existing autocommit-dependent transaction entry in the existing `committed_read` owned-read module. Feed-store bytes are an authenticated economic-reader dependency, so keep that unrelated reader byte-for-byte intact. Explicit BEGIN is for autocommit connections; SET TRANSACTION READ ONLY is for implicit transactions. Migrate source-publication proof, CLI shadow status, both shadow-service entry paths and retention metadata proof. The helper never commits, rolls back, closes or changes caller ownership. Do not silently change isolation, discard dirty caller work, or weaken actual read-only enforcement.

### Snapshot-free publication serialization

Keep coherent repeatable-read collection and exact native/context/receipt comparisons. In the existing shared positive/negative publication fence, acquire an EXCLUSIVE table lock on the singleton operational owner table before the first snapshot-taking query, then perform the existing owner and input row checks. Keep the original one-second lock timeout and collection deadline. This serializes only the existing short metadata publication boundary against owner row lockers and renewals; plain metadata reads remain available. No plan, account, command, book, corpus or financial-authority table is locked by this addition.

PostgreSQL documents acquiring an explicit table lock before the first repeatable-read query to establish the snapshot after conflicting writers finish: [LOCK](https://www.postgresql.org/docs/16/sql-lock.html), [application-level consistency](https://www.postgresql.org/docs/16/applevel-consistency.html). Reproduce both an owner renewal and a receipt-only diagnostic write while acquisition waits. Preserve mixed-native-write coherence, original expiries, negative publication, ACK atomicity and uncertain-commit handling. ACK uses its existing read-committed transaction and before/after guards; inspect and qualify that distinct path rather than imposing a second snapshot protocol on it.

### Positively identify the queued publisher

Use the existing unique worker registration row as the queue transaction's ownership witness. After releasing the job row and before joining the corpus queue, lock the exact (owner, job_id) registration for that transaction. Preserve finite queue admission, existing lease/fence revalidation, reentrant lock counts and disposal on uncertain acknowledgement. No schema, second queue or persistent process registry is introduced.

The common source-wait query can then associate either the held job-row transaction or the queued registration-row transaction with the exact database backend and its exclusive corpus lock request. A queued registration must still match the current job owner/fence and a fresh original lease. Its explanation is capped by that lease, the immutable job deadline and following open; a granted job-row writer keeps its original transaction/deadline checks. Missing, duplicate, foreign, expired, replaced, malformed or unregistered evidence cannot quiet a failure. This explains a typed refusal only; it does not admit a pin, publish data, relax a mutation guard or authorize trading. Immediate notification, durable reconstruction and panel consumers use the same proof contract.

### Deferred subject rollover

Extend the existing verifier-rollover classification to its positively typed foreground-DEFERRED state, requiring the parent's explicit supersession episode, current runtime, fresh ACTIVE_WORKER, matching close/publication, no latched failure and the original admission/supersession/worker/owner deadlines. Reuse the existing signed rollover shape and exact current subject binding. A stale arbitrary deferred subject without that episode remains refused. Do not manufacture queued/running work, renew clocks, claim a feed verdict, or grant financial authority. Apply the same eligibility in background capture and signed delivery, including feed-ready close-check classification where applicable. Preserve real negatives, expired yields, cold/unproved starts, missing workers and source mismatch refusals.

## Qualification and delivery

First demonstrate failing cases against the base. Use real concurrent PostgreSQL sessions for the queue and publication locks, notice-sensitive entry in ordinary and autocommit modes, and signed capture/delivery/review replay for the deferred transition. Include executed guard falsifiers, lock timeout/cancellation, ownership replacement, native/diagnostic changes, negative publication, ACK races and deadline/clock boundaries. Extend existing domain tests and their adjacent consumers; do not re-pin economic fixtures or run unrelated Wealth Core tests.

Use the existing Python 3.12/PostgreSQL 16 test image in one admitted network-disabled container at a time, with finite CPU, memory, PIDs and private tmpfs. Mount no production data or credentials. Retain exact commands, actual peak/cgroup events, failures and final qualification in bounded shared recovery evidence. Preserve all existing source witnesses and seal the exact operational successor using the canonical tool. Publish one ready-for-review PR against main and follow exact-head CI to green. Keep the active qualified host, application source, maintenance reader and production database unchanged.

## Audit disposition

The first two private PostgreSQL baselines reproduced six failing cases, with three controls passing: two implicit-driver notices, one registered queue with no explanation, owner-row and diagnostic-receipt serialization conflicts, and deferred predecessor rollover. The notice cases still enforced read-only mode; their defect is redundant transaction entry, not an observed write escape. Active atomic publication may legitimately outlive a committed lease, whereas queued work may not; the two cases retain distinct original expiry rules.

The transaction-start audit covered every executable BEGIN/SET TRANSACTION under Sentinel. Only source-wait proof and CLI status retained unconditional read-only BEGIN. Shadow preflight, operational advance and retention already selected the correct driver mode and now share that same helper. The helper uses the cursor interface supported by both drivers, preserves transaction ownership and does not clear an existing transaction.

The repeatable-read audit covered projection collection, both publication outcomes, receipt verification/rebasing and read-only observers. Positive and negative dashboard writes share the repaired pre-snapshot metadata boundary. Verifier renewal and financial/diagnostic publication have one session-lock owner and a serialized owned loop, with bounded native-subject retry; they do not have another independent writer renewing their owner row. ACK remains read committed, locking and checking the exact subject before and after its ledger mutation. A native change still invalidates collection, rather than being hidden by a blanket retry or isolation downgrade.

The queue audit includes freeze, candidate construction and publication, original job/fence recheck, heartbeat/reclaim access, nested session-lock counts, lock timeout, cancellation and uncertain acknowledgement/commit disposal. Registration acquisition and corpus acquisition consume one original remaining budget; time spent at the registration lock is deducted before joining the corpus queue. Queued proof reaches the shared immediate/durable notification classifier, and its original lease limits the retry marker. Independent contention without that exact registration/XID/key remains a warning.

The readiness audit includes current queued/running/deferred work, previous verified admission, running/deferred subject rollover, candidate checkpoint proof, feed-ready close-check placeholders, signed delivery, operator-review classification and HTTP health. Current-runtime diagnostics and typed foreground yield are checked again at delivery. Real negatives retain their red/failed status and cannot acquire progress evidence. No financial result is borrowed from a progress explanation.

The trace contains no duplicate completed price-part keys: 16 monthly price parts acquired 1,621,018 rows with 898 requests and zero recorded retries/rate limits. Coarse ticker-stage repetition omitted pagination identity and is not sufficient evidence of duplicate downloads. Publication 36 completed at 21:13:39.977559 and the plan was ready at 21:18:48.022543, waiting for Monday's open by 21:18:51.204273. No command was issued for that zero-buy/zero-sell plan. The 10.404-second feed red interval was a missing bounded explanation, not a measured feed rejection.

Idle cycle-event table counters remain an unresolved attribution/performance measurement: 1.52 sequential scans/second across all consumers versus approximately 1.50 in the previous capture. The already-repaired indexed witness is only one consumer. Without statement-level evidence, this PR does not invent a second cache, remove independent verification or claim a whole-system CPU improvement. Windows free RAM briefly reached 0.431 GiB during the close; PostgreSQL's memory-limit counter increased during file-cache reclamation, with zero OOM/deadlock/restart. This warrants continued resource observation, not a leak diagnosis or weakened backup/trading policy.

The first full identity check caught the feed-store helper placement crossing an authenticated market-data reader dependency. The selected final placement is the existing owned-read module, not a widened economic source exception. No economic fixture or manifest is re-pinned. The generated runtime catalog is regenerated from the same independently verified base after this placement change; all earlier inventories remain unchanged.

The adjacent feed-ready close-check review found that its new predecessor branch must share the same positive worker predicate and original heartbeat expiry as capture/delivery. Select one worker predicate for deferred work and predecessor rollover, and cap the feed-ready placeholder explanation at that worker expiry. A failed, missing, foreign-kind, future or expired worker cannot explain that rollover. This is a display-only restoration of the selected finite-clock contract.

## Completed local qualification

The retained JUnit evidence contains **730 distinct passing case identities**: 234 focused/readiness cases and 566 adjacent cases, with 70 overlapping. These are deduplicated passing IDs across targeted runs, not a sum of invocation totals. The final deferred/readiness module passed all **47** cases after the worker-expiry repair. The full adjacent selections contributed 281 and 291 passes, including notification reconstruction, ACK atomicity, retention admission, status transactions, foreground yielding, shadow service, opening observation isolation and snapshot admission.

Executed falsifiers remove the pre-snapshot lock, coherent isolation, exact native/receipt comparison, registered queue XID, original queue lease, remaining wait budget, deferred diagnostic/episode, worker eligibility and worker expiry. Their controls detect those omissions. The notice-sensitive real-driver checks cover both ordinary and autocommit entry, actual write refusal, and owned rollback/close behavior. The original first baselines reproduced six failing cases with three controls passing; the adjacent heartbeat-expiry baseline separately reproduced five valid failing cases.

The exact command arguments and intermediate failures are retained in the bounded shared recovery directory `close-root-fixes-20261204` (command JSON, JUnit, logs, cgroup results and source bundle). Source qualification preserves all **137** earlier inventories unchanged, adds the verified main inventory (identical Sentinel bytes to installed `6b3b6e2ac`), and keeps economic identity `72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6`. The generated runtime inventory still covers all 542 Python modules; actual executable identity includes every changed byte.

Qualification used one private Python 3.12/PostgreSQL 16 container at a time, no network, read-only source/root, no production data or credentials, one CPU, 192 PIDs, and fresh whole-host admission retaining at least 512 MiB of headroom beyond the selected cap. Focused runs used 384 MiB and adjacent runs used 640 MiB; completed corrected-cap runs peaked below 495 MiB with zero cgroup memory-limit/OOM events. One initial broader run hit the private 384 MiB cap and one private 192 MiB tmpfs exhausted WAL space; neither is counted as a completed passing run. Increasing only the admitted private cap and tmpfs to 640/384 MiB resolved those harness limits. A missing cursor method in retention wrappers and impossible foreign-producer negative fixtures were corrected; their valid final paths passed. No production process or policy was changed. A final read-only check found all seven existing containers running and healthy, without OOM, and the same host installer selector.

`git diff --check`, Python AST parsing of changed modules and `python -B tools/validate_test_responsibility.py --base e4ce75c6ea405d54bec7baf9171a5399c5bc0959` passed (13 owners, 1,154 test modules, no added incident-named file). No full local suite, Wealth Core suite, economic fixture re-pin, production fault injection, backup operation, installation or ACK was performed.

The actual pytest invocations below use `-q -p no:cacheprovider --disable-warnings --maxfail=8 --tb=short`. Intermediate invalid-fixture failures are explicitly distinguished from the final passing module, and all valid selected cases have passing evidence. Full exact-head and synthetic-merge CI is the PR delivery gate.

`focused-sealed-v2`: 147 passed before the additional feed-ready worker tightening.

```sh
python -m pytest \
  tests/sentinel/test_idle_root_source_handover.py \
  tests/sentinel/test_source_publication_wait.py \
  tests/sentinel/test_idle_publication_fence.py \
  tests/sentinel/test_close_deferred_readiness.py \
  tests/sentinel/test_corpus_writer_scheduling.py \
  tests/sentinel/test_panel_publication_wait.py \
  tests/sentinel/test_idle_commit_boundary.py \
  -q \
  -p \
  no:cacheprovider \
  --disable-warnings \
  --maxfail=8 \
  --tb=short \
  --junitxml=/evidence/focused-sealed-v2.xml
```

`final-qualified`: 231 passed; three invalid foreign-row fixture cases were replaced by valid absent-evidence cases and qualified in deferred-final.

```sh
python -m pytest \
  tests/sentinel/test_idle_root_source_handover.py \
  tests/sentinel/test_source_publication_wait.py \
  tests/sentinel/test_idle_publication_fence.py \
  tests/sentinel/test_close_deferred_readiness.py \
  tests/sentinel/test_corpus_writer_scheduling.py \
  tests/sentinel/test_panel_publication_wait.py \
  tests/sentinel/test_idle_commit_boundary.py \
  tests/sentinel/test_panel_readiness_handoff.py \
  tests/sentinel/test_close_dashboard_handoffs.py \
  tests/sentinel/test_close_signed_handoff.py \
  -q \
  -p \
  no:cacheprovider \
  --disable-warnings \
  --maxfail=8 \
  --tb=short \
  --junitxml=/evidence/final-qualified.xml
```

`deferred-final`: 47 passed; final complete deferred/readiness module.

```sh
python -m pytest \
  tests/sentinel/test_close_deferred_readiness.py \
  -q \
  -p \
  no:cacheprovider \
  --disable-warnings \
  --maxfail=8 \
  --tb=short \
  --junitxml=/evidence/deferred-final.xml
```

`adjacent-a-final`: 281 domain cases passed; three separately selected invalid foreign-row fixture cases were subsequently replaced and qualified in deferred-final.

```sh
python -m pytest \
  tests/sentinel/test_idle_root_fixes.py \
  tests/sentinel/test_close_producer_clocks.py \
  tests/sentinel/test_close_preflight_health.py \
  tests/sentinel/test_closing_data_notifications.py \
  tests/sentinel/test_close_signed_handoff.py \
  tests/sentinel/test_panel_readiness_handoff.py \
  tests/sentinel/test_deferred_subject_handoff.py \
  tests/sentinel/test_close_ack_notifications.py \
  tests/sentinel/test_retention_work_probe.py \
  tests/sentinel/test_source_completion_wake.py \
  'tests/sentinel/test_close_deferred_readiness.py::test_feed_ready_predecessor_keeps_current_worker_and_its_original_expiry[foreign_kind-RUNNING]' \
  'tests/sentinel/test_close_deferred_readiness.py::test_feed_ready_predecessor_keeps_current_worker_and_its_original_expiry[foreign_kind-DEFERRED]' \
  'tests/sentinel/test_close_deferred_readiness.py::test_feed_ready_predecessor_keeps_current_worker_and_its_original_expiry[foreign_kind-CURRENT_DEFERRED]' \
  -q \
  -p \
  no:cacheprovider \
  --disable-warnings \
  --maxfail=8 \
  --tb=short \
  --junitxml=/evidence/adjacent-a-final.xml
```

`adjacent-b`: 291 passed.

```sh
python -m pytest \
  tests/sentinel/test_close_dashboard_handoffs.py \
  tests/sentinel/test_operational_projection_service.py \
  tests/sentinel/test_observer_attempt_store.py \
  tests/sentinel/test_verifier_foreground_yield.py \
  tests/sentinel/test_idle_scheduled_observation.py \
  tests/sentinel/test_install_reviewed_command_environment.py \
  tests/sentinel/test_shadow_service.py \
  tests/sentinel/test_rolling_status_transactions.py \
  tests/sentinel/test_opening_observation_isolation.py \
  tests/sentinel/test_snapshot_scan_admission.py \
  tests/sentinel/test_retention_work_probe.py \
  -q \
  -p \
  no:cacheprovider \
  --disable-warnings \
  --maxfail=8 \
  --tb=short \
  --junitxml=/evidence/adjacent-b.xml
```

The adjacent test-port audit additionally found the scoped-JIT acquisition-hint wrapper lacked the driver cursor interface. Its real PostgreSQL reproduction failed before correction and passed afterward (one additional distinct case, no Sentinel source change):

```sh
python -m pytest tests/sentinel/test_retention_pin_planning.py::test_acquisition_hint_is_scoped_and_restored -q -p no:cacheprovider --disable-warnings --maxfail=8 --tb=short --junitxml=/evidence/retention-adapter-final.xml
```

CI's rolling shard additionally exercised the strict coordinator SQL fixture through freeze, build and publication. Nine cases rejected the newly required worker-registration row-lock query before their intended phase/cleanup assertions. The fixture now admits only the exact registration query and owner/job pair, and asserts registration occurs before each phase enters the corpus queue. The complete unchanged coordinator, original mutation guards, exception ordering and uncertain-response/disposal cases pass (11 cases; no Sentinel source change):

```sh
python -m pytest tests/sentinel/test_rolling_writer_schedule_integration.py -q -p no:cacheprovider --disable-warnings --maxfail=8 --tb=short --junitxml=/evidence/rolling-coordinator-final.xml
```

The other CI finding was the latest historical backup/opening handover test comparing the current tree against its old four-file release delta. It now compares the authenticated retained release inventory to that same predecessor, preserves the original four-file set, closure, history digest and economic digest, and separately proves the current complete successor maps to that release. Its three unknown-neighbor refusals remain intact. Combined coordinator and old/new source-history qualification passed all 23 cases:

```sh
python -m pytest tests/sentinel/test_rolling_writer_schedule_integration.py tests/sentinel/test_backup_open_source_handover.py tests/sentinel/test_idle_root_source_handover.py -q -p no:cacheprovider --disable-warnings --maxfail=8 --tb=short --junitxml=/evidence/ci-fixtures-final.xml
```
