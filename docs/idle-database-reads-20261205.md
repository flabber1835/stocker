# Repeated idle database reads, 2026-12-05

Continue the owner's qualified local-install-before-PR experiment. Main remains
dc029c3b915e6c5ba8691c833881b7f2b92529ae; the installed local predecessor is
b7f3f1f137a01933ef84231c9c09e67b648bfed0 with its completed VERIFIED backed
delivery receipt. Preserve that receipt, the original ACTIVE anchor, PAPER-only
financial authority, canonical book/journal, UNKNOWN handling and archive-on
PostgreSQL identity. No push or PR precedes the owner's review of measurements.

## History representation

The matched capture recorded about 151,000 SQL executions/transaction-control
statements in fifteen minutes. Four cycle histories used by one current lineage
validation contain 5, 6, 23 and 421 events. Their decoded graphs occupy about
5.9, 5.9, 5.9 and 3.9 MB. Every one exceeds the existing 2 MiB retained-graph
budget, so even an immediate second validation reloads every payload. Native
row witnesses pass; the cycle index already exists. This is a cache admission
failure on real diagnostic sizes, not a missing index or stale-input permission.

Retain cycle event material as compressed canonical JSON, using the standard
library's low-cost compression. Keep the process-wide 2 MiB retained budget,
32-entry limit, 1,024-event limit and original absolute sixty-second clocks.
Bound an admitted entry's uncompressed JSON to 4 MiB, using incremental encoding
and bounded decompression; retain a 2 MiB limit for any single encoded event.
This is an encoding/input bound, not an increase to
retained memory. Larger material follows the original complete-read path.
Count compressed bytes, identity and representation overhead toward retention.
Return a freshly decoded graph on each hit; callers cannot mutate retained data.
Control-history projected material retains its existing representation.

Every hit still requires the complete fresh native row/storage/catalog/role/
database/server witness in the current SQL statement snapshot. A miss still
reads its payload in that same statement. Insert/update/delete, replacement,
rewrite, restore, role/schema changes, assigned writers, unsupported sources,
clock reversal and expiry retain existing invalidation or full-read behavior.
Malformed local encoding is optional-cache failure: discard it and use the
original complete read, never return a remembered positive result. All cycle
identity, legal-edge, predecessor, recovery, transport and current-field checks
continue on every validation call. No complete validation verdict is cached.
Historical event records and their diagnostics remain unchanged.

Production plans also show that an ordinary cross join can scan a small payload
index before evaluating the unchanged witness. Put the payload behind a
correlated lateral subquery with an explicit optimization boundary. Evaluate
its witness-only miss condition before opening the payload scan. Preserve the
single statement snapshot, selected columns and final ordering; verify both
small indexed and large sequential payload scans execute zero times on a hit.

## Optional catalog reads

An allow-absent call currently bypasses the native catalog proof even when a
qualified component is present. Permit only a previously successful full
comparison to be reused under the existing fresh complete native identity.
Continue full absence checks for a missing component; never cache absence.
Pass allow-absent through on misses, retain the thirty-second absolute clocks,
and keep unsupported components, views, roles, snapshots and writers on their
original full-comparison path. Missing/orphaned/partial/changed objects still
invalidate the positive witness and refuse as before.

## Qualification and trace audit

The trace also contains 603 randomly named streaming cursors (1,809 utility
query shapes). `committed_read` obtains its independent proof connection through
`guarded_administration.fresh_connection_factory`, which directly opens the
driver and bypasses the existing bounded portal adapter. Route that factory
through `feed.store.connect` with the same reconstructed target/password,
autocommit=False and five-second connection timeout. Preserve fresh connection
ownership for each proof, psycopg 2 fallback, streaming/HOLD semantics, explicit
caller names, reservation ownership and all administrative authority checks.
Do not reset statistics, disable utility tracking or increase its allocation.

Use realistic large event details in private PostgreSQL tests. Prove a warm
payload scan executes zero times; test native changes, budgets, oversized and
damaged compressed input, caller mutation and expiry. Execute removals of the
new bounds/invalidation guards as falsifiers. Exercise optional-present,
optional-absent, orphan/damage, drop-without-epoch and restricted-reader cases.
Retain exact source seals and economic settings; do not repin old fixtures.

Audit the capture's idle transactions, CPU throttling, health subprocesses,
memory/driver counters, SQL errors/locks, statistics evictions, temporary files
and oversized diagnostic fields. Distinguish observer work from application
work. Leave required financial observations and fixed proof deadlines intact.
Install through the existing backed local coordinator and compare another
complete fifteen-minute capture with two scheduled shadow validations after
the startup interval has settled. Restore temporary query logging exactly.
