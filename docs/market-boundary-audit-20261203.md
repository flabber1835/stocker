# Market-boundary audit, December 3, 2026

Reviewed base: `94c621d1b8d92252c05759399224aabf98103001`.
Implementation decision: [consolidation contract](market-boundary-consolidation.md).
Delivery: PR 670, one branch, no merge or installation.

## Scope and method

Followed the deployed worker and publisher compositions through close discovery,
source acquisition, publication, shadow progress, preparation, waiting/opening,
execution/reconciliation, terminal certification, idle authority renewal,
independent verification, signed projection, HTTP display and notifications.
Read the deployment, architecture, execution, controller and Wealth Core
certification/design contracts before evaluating shared boundaries. Reviewed the
recent changes to these paths, including the fixes already in PR 669.

The audit distinguishes repeated computation from repeated observations that
establish authority. It does not infer permission from a successful prior read,
an execution success, a displayed status or the absence of a broker response.
The running deployment, protected backtest, canonical book and journal were not
changed. No production credentials, volumes or networks were used for tests.

## Findings and disposition

| Finding | Evidence and consequence | Disposition in this PR |
| --- | --- | --- |
| REST diagnostic selects SSE | `FinancialGradeAlpacaExecutionBroker.legacy_rest_recent_fills_probe` called a parent `recent_fills` that dispatched back to the final class's SSE override. A REST diagnostic could therefore exercise the wrong endpoint and correction semantics. | Explicit `_rest_recent_fills`; regression observes the actual REST route and an executed dispatch falsifier. |
| Production adapter depends on successive overlays | Final behavior inherited the original adapter through the intermediate hardening class. Its implicit dispatch caused the diagnostic defect above. | Final adapter derives from the original transport and selects the three reviewed hardening helpers explicitly. Historical ticker variants retain their separate uncertified identities. |
| Attempt admission is embedded in presentation | `Reader.read` mixed new/retried attempt identity, queue/work/total budgets, retained results and row presentation. | Pure typed `_AttemptBudget` admission and one `_begin_attempt` transition. Preserve original retry budgets and all separate negative, identity-failure, supersession and uncommitted failure states. |
| Progress classification is repeated | Validated handoff metadata was interpreted again as raw dictionary flags in display projection. | One typed `CurrentProgress` result supplies validated variant and minimum original deadline; old wire bytes and the deadline compatibility entry point remain. |
| Restart sale barrier obscures execution stages | Execution mixed journal/observed sale union classification into the submission orchestrator. | Pure `ReductionBarrier` stage. Its observed-but-unadopted sales remain blockers even if sizing gives zero delta. Reconciliation, settlement and submission order remain unchanged. |
| Shared read coordinates lack explicit lifetime | Facts/native subjects/basis already avoided repeated setup, but their transaction ownership was a caller convention. | Finite `ReadFrame` binds connection, database, transaction start, isolation, snapshot, roles, search path and read-only setting; refuses lifetime or transaction-context escape. Its marker uses qualified built-ins. No permission survives the operation. |
| Account proof has bounded N+1 SQL | Up to 16 individual edge queries followed the bounded append inventory. | One ordered SQL batch; preserve each physical row version, counter delta, trigger predicate, allowed-field comparison, finite positive equity and clock fence. Retained pre-change SQL is the independent differential oracle. |
| Fill collection repeatedly scans receipts | Coverage scanned receipts per command; collision checks scanned them per alert. Fresh outbox reads loaded unrelated payloads. | Scope reads to candidate client/fill keys, build exact Fraction coverage and receipt indexes once, retain all duplicate provenance comparisons and the fresh post-network read. |
| Fill reads create repeated clients | The PAPER collector did not enter the adapter's existing finite observation scope. | One client per bounded PAPER observation; normal exit/cancellation closes it. Every GET still checks transport authority; account brackets remain. |
| Due collection priority is implicit | Fixed account/fill/issuer iteration could put a newly due fill behind another job after a slow account read. | Recompute oldest-due selection after each bounded job, fill wins ties, each kind runs at most once per sweep. Preserve intervals, timeouts, reservation retry and issuer deferral. |
| Close acquisition repeats invariant hashing | Every month recomputed identical selection/action digests; reference payload was serialized/hashed twice. | Hoist generation digests. Retain reference hashing after the prototype failed physical-reader qualification; independent fingerprints remain separate. |
| Close traversal repeats navigation round trips | Each traversal asked for the next session after every session's payload stream. | Prototype rejected by the pinned economic-identity gate. Retain the existing index navigation, per-session C-collation streams, independent verifier and final binding reread. |

## Decisions to retain existing mechanisms

These are deliberate audit conclusions, rather than additional patch layers:

- Keep the distinct execute and recover operation grants, mutation locks,
  journal commits and fresh sizing/funding barriers. A shared large orchestrator
  would obscure different authority and restart semantics. The extracted sale
  stage is pure; it does not relocate broker or journal I/O.
- Keep retained negative results, identity failures, failed-attempt publication
  and supersession separately represented. Replacing all Reader attributes with
  one tagged state would require many compatibility forwarding fields and make
  the atomic publication contract harder to review. Admission is the first
  cohesive state boundary; no duplicate authoritative lifecycle was added.
- Keep `supervisor_io`, callback supervision and the idle-authority observer's
  role-specific process policies. They differ in fork/spawn, process groups,
  packet protocols, cancellation and reap ownership. Shared mechanics already
  exist; no measured duplicate warrants combining those policies.
- Keep calendar session windows as the sole exchange-clock authority. Purchase,
  reduction, HTTP headers, verifier queue/work and display deadlines have
  different endpoints. A common generic timeout would erase those distinctions.
  Existing exact-boundary/clock-regression falsifiers remain the gate.
- Keep independent account/positions/orders observation brackets, corpus binding
  rereads, final transport checks and publication fences. Their repetition closes
  races; none is a computation cache candidate.
- Keep SHADOW's complete retained dependency inventory. A revision-only shortcut
  would miss changes in dependencies which the current inventory detects.
- Keep the complete 300-session production acquisition and independent expected
  keys, price domains and provider corroboration. A new-day-only refresh is not
  equivalent in the presence of corrections or corporate actions.
- Keep the authenticated source registry and its existing generator. There are
  135 retained revisions and 541 candidate members excluding the self-pinned
  checker after this seal. A single Windows Python 3.12 warm-filesystem probe
  decoded and authenticated the 422,161-byte catalog in 0.184749 seconds. This is
  not production latency evidence and does not justify a process-global success
  cache. Exact bytes, closure pins and changed/missing/extra-member refusals stay
  fresh. No historical or economic witness was deleted or repinned.
- PR 669 already fixed numeric thread oversubscription, same-tick cycle lineage
  reuse, fresh producer clocks, atomic reader capture and unnecessary global
  expected-key sorting. Those repairs are retained rather than recreated.

## Measurements and qualification

Mechanism counts, not an end-to-end speedup claim:

| Mechanism | Before | After | Qualification |
| --- | --- | --- | --- |
| Sixteen account edges | 16 edge SQL calls | 1 edge SQL call | PG differential counts actual calls and compares every result with retained SQL. |
| 300-session navigation | 301 next-key metadata reads per traversal | Prototype proposed 1; rejected | Candidate changed the qualified physical-reader contribution; existing traversal retained. No speedup claimed. |
| Fill coverage/receipt matching | Repeated command/receipt and alert/receipt scans | One coverage pass and one receipt index per observation | Exact Fraction totals, duplicate provenance, immutable conflicts and post-network reread regressions. SQL still performs its own qualified reads; no new database index is claimed. |
| Generation digests | Two invariant digests per month | Two per acquisition | Existing acquisition/recovery manifest and economic-identity tests must remain unchanged. |

The first Linux run passed 2,503 cases in the affected shard and failed the
independent pinned economic identity. A diagnostic probe replaced only the
candidate `feed/rolling_builder.py` and `feed/acquisition_parts.py` source reads
with the verified base bytes: the identity changed from
`59577944bdb04f07be61ac93fd2f7953014c73429de0698e9b54709ba3988637` back to
`72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6`.
Only the physical rolling-builder contribution differed. Both prototypes and
their prototype-only tests were removed; no manifest, historical witness or
economic golden was changed. The pre-existing acquisition mutation probe again
targets its original code. This refusal is why physical read simplification is
recorded as a rejected proposal here.

Portable local checks initially passed on Python 3.12:

```text
python -m pytest tests/sentinel/test_market_boundary_consolidation.py tests/sentinel/test_alpaca_certification_boundary.py tests/sentinel/test_limit_day_transport.py tests/sentinel/test_url_selected_transport.py -q --disable-warnings --maxfail=2 --tb=short
169 passed before removing the two rejected-prototype tests; final count recorded in PR metadata

python -m pytest tests/sentinel/test_verifier_queue_wakeup.py -k 'coalesc or resource_grant or clock_high_water or public_queue_bound or stale_queue_guard or expired_queue_guard or owner_admission_guard or metadata_read_cannot or negative_visible' -q --disable-warnings --maxfail=2 --tb=short
23 passed, 57 deselected
```

Used a disposable dependency directory with the repository's qualified HTTP and
calendar versions. Initial native probes with an unqualified HTTP version,
missing optional dependencies or Linux-only process/PostgreSQL fixtures were
environment failures, not passing qualification; the successful commands above
are the portable results. `git diff --check` and Python 3.12 parsing also pass.

Local additional-container admission refused with
`ADDITIONAL_WORK_WINDOWS_MEMORY_PRESSURE`: 871,989,248 Windows available bytes,
below the 1 GiB reserve even before the proposed 768 MiB container. No reclamation,
production container execution or resource-limit bypass was attempted.

Linux CI owns the remaining real PG16 and process qualification. Added bounded
account differential and transaction-lifetime/context falsifiers and fill-client lifetime coverage. Added a real journal/reconcile/
executor close-holiday-idle-open-partial-UNKNOWN-restart-early-close sequence
under the existing simulator test owner. This is execution/scheduling evidence;
it does not replace current-profile source, issuer, worker, backup or delivery
qualification. Existing current-profile workflow/process-recovery, production
composition, idle-open endurance, source correction, kill/takeover, negative
proof, backup/publisher contention and display/ACK tests retain those owners.

CI status and final exact head will be recorded before marking the PR ready.
