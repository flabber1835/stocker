# Bounded reuse of unchanged operational read material

Decision, 2026-12-05. This changes read work, not financial authority or PAPER
installation. The installed release remains unchanged until reviewed delivery.

The December 5 samples found 970 complete control-history reads and 339 cycle
history reads in six minutes, with unchanged histories. Repeated exact catalog
comparison and UUID-named SQL portals added work and evicted useful query
statistics. A full WAL scrub after PostgreSQL restart was a separate, necessary
cost; subsequent maintenance already reused its finite proof correctly.

## History material

Reuse bounded event material under a fresh PostgreSQL physical-row witness.
Obtain the witness and any miss payload in **one SQL statement**, so they use
the same MVCC snapshot even for READ COMMITTED callers. Include database/server,
postmaster, role/search-path, transaction epoch, relation/storage/column versions
and every selected event's seq/tableoid/xmin/ctid. Updates, deletes, same-count
replacement, restore, table rewrite, role changes and transaction-ID wrap must
invalidate reuse. Exclude RLS/rules, non-origin sessions, assigned write
transactions and unsupported/restricted connections; these retain full reads.

Only complete control and per-cycle event material can be reused. The control
singleton is compared afresh. Cycle identity, legal edges, materialized fields,
predecessors, transport history and recovery authorization still run on every
call. Never cache the whole cycle-validation result across calls. Process memory
is bounded by entry count, payload size and an absolute 60-second lifetime;
hits do not extend that lifetime, and failed validation is not positive proof.
Keep the existing writer-owned structural scope and health-only control proof.

## Catalog work

Extend the existing native catalog proof only to fully covered, pinned additive
components. Preserve absolute expiry and all native identity/DDL damage checks.
Only coherent read snapshots may reuse a comparison. Unsupported components,
absence probes and write transactions continue full pinned comparisons. Do not
replace schema validation with a table-exists check or a mutable revision alone.

## Streaming and statistics

Install a shared per-connection bounded pool at the production psycopg 3 server
cursor factory, covering all four generated-name sites without editing their
SQL or compiler implementations. Concurrent
and nested readers must get different slots; closed slots are reusable across
calls. Preserve batching, HOLD semantics, SQL predicates/order and cleanup on
failure, rollback or generator close. Exhaustion refuses rather than allocating
unbounded names. Do not disable utility statistics, enlarge their shared-memory
budget or replace streaming with client-side buffering.
Each reservation has a private ownership token: closing an old cursor twice
cannot release a slot subsequently reserved by another cursor.
Psycopg skips server CLOSE in an aborted/unknown transaction even while marking
the local cursor closed. Quarantine an uncertain HOLD reservation until the
connection closes; never allocate its possibly surviving server portal to a new
reader. The same finite capacity limit applies, and healthy reuse adds no portal
catalog queries.

The adapter stays inside `feed/store.py`; the closed page-read dependency witness
admits only its exact reviewed successor bytes. Refresh the source-profile and
self-normalized checker byte pins, preserving the economic contribution maps,
canonical outputs, pure read contract and unknown-byte falsifiers. Explicit
caller portal names and custom factories remain caller-owned. The legacy
psycopg 2 fallback retains its existing behavior; production uses psycopg 3.
The historical physical-read witness also admits that exact connection-adapter
successor against its original store digest. This is necessary for reconstructing
the already-qualified older compiler/storage bundle; updating only the current
page-read witness would silently change that bundle's economic identity. Bind
the exact successor in the self-pinned witness implementation, keep its original
compiler and dependency maps, and continue rejecting every unknown store byte.
`feed.store` is itself a retained input compiler as well as a page-read
dependency. Preserve its original contribution for this one complete successor,
with a mechanical byte reversal proving that every pre-existing statement is
unchanged except connection wrapping and the explicit capacity exception.

## Composition and adjacent patterns

The composition worker currently reserves its 20-second deadline inside a
30-second display lifetime, yielding about eight seconds between compositions.
Retain that finite display contract and fresh liveness overlays. Remove duplicate
history/catalog work below it; a financial revision alone is not a complete
cache key for alerts, ownership, review or timed transitions. Financial receipt
refresh retains the original observation/expiry and single owned worker.

Audit the other event replayers, schema callers, polling loops and named portal
sites. Apply the same material reuse where the full dependency witness is
available. Leave broker/recovery/lease checks and full WAL scrubs fresh. Record
the call sites, remaining intentional work, corruption/expiry falsifiers and
measured isolated query reduction before delivery. No production counters are
reset and no application installation is part of this change.

| Pattern/site | Result |
| --- | --- |
| `automation.control_integrity._replay`, including ordinary service/panel/health reads | Shared native-witness material proof; fresh singleton comparison; assigned writers retain complete replay. |
| `automation.integrity._cycle_events`, including recursive prospective predecessor checks | Reuse event material only. Every caller still validates identity, edges, current cycle fields, predecessors, transport and recovery authorization. Restore batch reads retain their existing caller-owned batch. |
| `feed.store.streaming_cursor`, `feed.rolling_store._stream_rows`, `shadow_observation` split reader, `shadow_status_material._witness` | All four production connection paths use the bounded portal factory. Batching, HOLD and caller SQL stay intact. |
| Additive catalog calls for evidence, mirror, generation admission, review, notification completion, checkpoint access and revision commit | Reuse full pinned comparisons through the existing native proof. Include explicitly declared index relation and parent-table versions, including index-only components. |
| `feed.normalized_layout` views and unsupported schema readers | Full comparison remains: table/trigger versions alone cannot prove a view's rewrite dependencies. |
| `panel.sources._read` and its owned connections | Short read-only repeatable-read transactions, ended after success or failure. This permits coherent catalog reuse and avoids holding an old display snapshot between independent reads. |
| `automation.health_control`, service `idle_cycle_witness`, `AlertSchemaCheck` | Existing native proofs already avoid blind full replay on ordinary unchanged health/idle polls. Fresh leader, control and alert observations remain required. |
| `automation.outbox.NotificationHistoryRepair` and completion batches | Existing ten-second pacing and durable exact tuple completions bound repeated classification. Legacy fallback scans are intentional on an unqualified predecessor; no new authority is inferred. |
| Financial readers, SHADOW `StatusMaterialMemo`, feed byte/readiness proofs | Already owned, bounded and finite. Retain refresh/scrub clocks and negative/UNKNOWN behavior; no evidence of overlapping successful verification stampedes in the measured samples. |
| Execution command journal, revocations, cash/position/open-order and recovery checks | Mutable execution/reconciliation authority; keep fresh. The event material cache never replaces these decisions. |
| Legacy ownership-file audit count | Full file parsing is limited to lifetime handover events and is never ownership authority. Database binding remains fresh; no measured recurring-growth cause justifies changing the protected file reader. |
| Backup WAL hashing | Full post-restart integrity scrub was real work; following passes reused the existing proof. Keep durability and original byte-proof deadlines. |

The history cache intentionally falls back above 1,024 selected events, for
restricted/non-native sources, or when its retained budget cannot admit an
entry. Utility statistics now retain useful query families instead of UUID
churn, so these fallback reads can be identified without resetting counters.
This work does not establish that every Windows/WSL CPU or memory allocation
comes from Sentinel; Windows kernel pools and desktop Git snapshots are separate.

## Qualification

Reused `sentinel-ci-review-pg16:20261108` with Python 3.12.13, private PostgreSQL
16 clusters, one CPU and 1,536 MiB. No installed PAPER database was used. The
following two runs passed 201 and 175 tests respectively (369 distinct tests):

```sh
python -m pytest tests/sentinel/test_economic_implementation_boundary.py tests/sentinel/test_physical_read_source_basis.py tests/sentinel/test_panel.py -q -x -p no:cacheprovider --junitxml=/work/.codex-tmp/idle-read-compatibility.xml -o junit_logging=all

python -m pytest tests/sentinel/test_bounded_read_portals.py tests/sentinel/test_idle_history_material.py tests/sentinel/test_dashboard_catalog_proof.py tests/sentinel/test_automation_store.py tests/sentinel/test_automation_composition.py tests/sentinel/test_automation_generation.py tests/sentinel/test_operational_composition_reuse.py tests/sentinel/test_physical_read_source_basis.py::test_portal_adapter_preserves_only_exact_historical_read_dependency tests/sentinel/test_physical_read_source_basis.py::test_portal_adapter_preserves_every_existing_store_byte_and_contribution tests/sentinel/test_physical_read_source_basis.py::test_removing_portal_store_byte_guard_has_a_falsifier tests/sentinel/test_economic_implementation_boundary.py::test_opening_read_optimization_requires_one_complete_storage_version tests/sentinel/test_economic_implementation_boundary.py::test_current_exact_economic_implementation_records_new_source_identity tests/sentinel/test_economic_implementation_boundary.py::test_complete_current_production_strategy_preserves_financial_settings -q -x -p no:cacheprovider --junitxml=/work/.codex-tmp/idle-read-runtime-final.xml -o junit_logging=all
```

Set `SENTINEL_REPO_ROOT=/work`, `PYTHONPATH=/work:/work/shared:/work/scripts` and
`PYTHONDONTWRITEBYTECODE=1`; mount the checked source at `/work`. Local image tags
confer no CI, installation or financial authority.

Measured work reductions in the isolated database:

- A 349-event control history needed one full payload decode/replay across 30
  unchanged reads. The warm SQL payload scan executed zero times.
- Catalog checks fell from 43 statements/728 shared buffers to 16/327.
- Forty streams issued 120 DECLARE/FETCH/CLOSE calls in three statistics entries.

Eight temporary guard removals each failed their corresponding regression,
then source bytes were restored exactly: event witness, catalog identity,
absolute expiry, assigned-writer exclusion, entry/byte budgets, portal pooling
and reservation ownership. The HOLD regression first reproduced DuplicateCursor
without quarantine and passed with it. A separate falsifier detects removal of
the store compiler's exact-byte guard. Syntax compilation and `git diff --check`
passed. The full suite and Wealth Core test suite were not run.

These are reductions in repeated work, not a measured whole-VM CPU percentage.
Compare normal idle CPU after reviewed installation and after restart scrubs
finish; keep the same input/proof phase when comparing observations.

## CI source-seal follow-up

The initial PR omitted the complete-release source seal. CI's existing early
release gate correctly rejected that package before the parallel safety lanes.
Regenerate the seal with the canonical `scripts/sentinel_source_history.py seal`
serializer, using installed main `777b52872f78e8846b000e7bd66805ed353fdbff`
and reviewed source candidate `75bad642a3903ed16b5dfdd8bb0a124060fde22f`.
Retain the installed inventory and every earlier independently pinned map; admit
only this complete candidate, including `automation/history_material.py`.
The existing missing/extra/changed-file and retained-closure falsifiers remain
required. This restores the documented seal contract and grants no financial
authority or installation permission.

The complete suites also exercise older byte-reconstruction fixtures. Reverse
only the exact reviewed catalog wrapper and physical-read witness before their
existing historical overlays; assert the original predecessor byte hashes and
refuse unknown bytes. Keep the older handover inventory counts and aggregate
hashes unchanged by excluding the newly retained installed release from those
historical windows. Compare the fee-era file additions at its immutable release,
while the complete seal independently checks current HEAD. None of these
test-only adapters changes production source admission or financial identity.

Panel test connections must implement rollback, and session setup must commit
before the panel assigns its read-only repeatable-read transaction policy. The
bounded read test now requires both the opening and closing rollback. These
fixture corrections preserve the transaction boundaries used to prevent stale
history witnesses across display reads.
