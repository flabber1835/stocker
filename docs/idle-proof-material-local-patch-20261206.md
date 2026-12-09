# Local proof-material experiment, 2026-12-06

The owner authorized the next local patch, installation and monitoring before a
PR. The independently fetched base and installed signed release are
`5fcde6074c6838f96bd277217a3f1d97eb8ef084` (PR #682). Reuse the existing
checkouts, qualify a clean feature commit and use the backed local coordinator
with that release's actual completed ACTIVE receipt. Preserve PAPER authority,
the canonical book/journal, UNKNOWN handling, the selected backup policy and
PostgreSQL identity. No PR precedes review of the measurements.

## Fresh cycle selection with bounded diagnostic material

The observed WAITING_OPEN diagnostic is 1,176,227 JSON bytes; its retained
cash-correction proof accounts for 1,171,260. Scheduler discovery repeatedly
returns the same current/predecessor cycle payloads. The existing idle shortcut
correctly declines the real five-cycle, 461-event ancestry, including its
STALE_PREFLIGHT_RECOVERED predecessor. Keep that bound and recovery exclusion;
all legal-edge, lineage, recovery and transport validation remains active.

Introduce a private bounded cache of diagnostic input material for the store's
ordinary full-cycle readers. Every query still evaluates its actual selection,
ordering and all other cycle columns at PostgreSQL. A single SQL statement
compares a fresh native row/storage/catalog/database/server/role identity with
the candidate's original identity. Only its matching diagnostic payload may be
omitted from the result; a miss returns the actual diagnostic in that statement.
Use an explicit conditional expression so a hit does not detoast the diagnostic.
Never retain a cycle selection, complete CycleRecord or validation verdict.

The identity includes table/row native versions and location, relation storage,
column definitions, current database and physical server incarnation, wrap
epoch, role/search path and replication mode. Ordinary public tables without
rules/RLS and an unassigned caller transaction are required. Restrict admission
to the server-reported current superuser capability, avoiding optional witness
function privilege errors at executor startup for restricted roles. This report
changes on SET ROLE; the SQL witness still binds current_user/session_user.
Assigned writers,
locking reads, unsupported drivers/cursors/JSON codecs, unsupported native
catalogs and insufficient witness privileges retain the original complete read.
Metadata and a miss payload share one statement snapshot at READ COMMITTED too.

Retain at most 32 entries and 2 MiB of compressed bytes plus representation
overhead per process. Retention has original absolute 60-second monotonic and
wall clocks; a hit cannot renew them. Bound an admitted input graph to 8 MiB,
100,000 nodes and depth 32, and its encoded JSON to 4 MiB. Admission may allocate
only the bounded graph's serialization, then rejects an oversized encoding.
Only ordinary finite JSON values qualify. Each hit decodes a fresh dictionary;
caller mutation cannot change retained material. A damaged, expired or invalid
candidate detected after SQL falls back to the original entire query, so headers
and payloads from separate READ COMMITTED snapshots are never combined. Missing,
updated, deleted/reinserted, rewritten, recreated or differently scoped rows
must invalidate. A cache failure supplies no authority.

## Status projections

The panel cycle query may omit only the unused cash-correction proof field from
its diagnostic projection. Retain the remaining diagnostic fields required for
execution progress, recovery and error explanations. The trial/status identity
check receives an explicitly typed small cycle status rather than a partially
populated financial CycleRecord. Full store readers and every financial lineage
comparison retain the complete durable diagnostic. Stored records and audit
evidence are unchanged.

## Publication lock sequence

The fast publisher currently assigns an XID through operational row locks before
checking schema definitions. The catalog cache correctly refuses assigned
transactions, causing full comparisons on every publication. Keep its existing
eligibility rules, 30-second clocks and native witnesses unchanged.

For this short publication transaction only, acquire the operational owner table
EXCLUSIVE lock already used today, followed by SHARE locks on operational read
revisions and verification receipts, before the first row SELECT. These are
transaction-owned locks on operational evidence, not on plans, commands,
financial authority or the execution writer. They wait for earlier writers and
hold those inputs stable until publication. The fresh repeatable-read snapshot
then reads owner, subjects, physical context and exact receipt versions without
assigning an XID. The existing catalog cache can operate normally. Keep the
final dashboard row lock and fresh publication-owner/expiry checks at the actual
write, and keep input mismatch refusal and rollback behavior.

Use the existing 1,000 ms lock timeout and established owner -> revisions ->
receipts order. No collection, financial verification or broker I/O occurs
inside this short fence. Leave the ACK row-lock protocol unchanged. Qualify
concurrent input and owner writers, timeout/rollback, missing or altered input,
expiry and atomic review/snapshot publication. Wider operational table locks
must not create a new sustained wait or deadlock.

## Qualification and observation

Use native PostgreSQL tests with the actual diagnostic scale and recovery-shaped
ancestry. Assert fresh output, zero warm diagnostic bytes, independent caller
objects, original clocks and limits; mutate every native invalidation surface.
Measure the real warm server plan and toast work. Run cache-guard and lock-fence
removal falsifiers, plus relevant existing store, lineage, panel, publisher,
catalog and source-boundary tests. Preserve all historical economic hashes and
fixture counts; qualify an exact closed operational successor.

Install through the backed local path only after qualification. Measure two
scheduled shadow validations in the same 15-minute resource/query capture, plus
a separate query-logging-off segment. Verify exact logging restoration and
unchanged financial state. Record SQL counts, payload traffic, CPU, throttling,
transactions, memory/reclaim, query errors and waits. Do not reset statistics.

WSL 3.0.5's default memory reclaimer requires a two-minute CPU window at or below
0.5%; observed idle CPU remains above it. This experiment changes no VM limit,
reclaim mode, swap, restart policy or protected backtest. A smaller host-memory
ceiling requires separate startup/preparation/backup/backtest peak qualification.
