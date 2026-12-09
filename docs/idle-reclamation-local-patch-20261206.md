# Local idle reclamation repair, 2026-12-06

Decision before implementation. The owner authorized this local patch,
installation and measurement before a PR. Continue the existing clean local
successor of fetched main `5fcde6074c6838f96bd277217a3f1d97eb8ef084`, retaining
installed predecessor `74017e27b0a3663e4c59051a7c2ba60f1197f3a4` and its evidence.
No remote publication precedes the owner's review of local measurements.

The logging-off, job-free 200-second baseline was 3.21% whole-VM CPU with zero
eligible two-minute reclaim windows. Separate passive process accounting found
at least 0.73% whole-VM CPU in health checks alone. An active-Python verifier
sample attributed 76 of 119 stacks to issuer status diagnostics. Collector
samples caught repeated cold account/PAPER imports in unrelated jobs. These
measurements identify work to remove; they do not establish the eventual saving.

## Health transport and startup

Use the existing supervisor-owned WarmHealthReader transport for shadow Docker
health. Every request calls the existing `_health` and bounded three-second
`_health_snapshot` helper. Warm the projection module once before the private
reader forks; do not retain a health verdict, database connection or transaction.
Keep the same heartbeat, latch, pending/UNKNOWN acknowledgement, live-worker,
inventory/HMAC, temporal boundary, renewal and financial fallback predicates.
The parent pulses only while its ordinary heartbeat succeeds. Missing, stale,
wedged or stopped transport fails closed. Reader shutdown and parent-death
handling must dispose of helpers and the socket. An explicit `--direct-health`
preserves the original standalone diagnostic; `--service-health` remains a
separate weaker process-only diagnostic and is never selected for Docker.

Extract the collector's unchanged 75-second heartbeat predicate into a stdlib-only
module and route the exact `--health` CLI to it before importing the collector.
Keep the public `health()` alias, file path and future/stale/malformed refusal.
Do not change any health interval, freshness window, retry or Docker timeout.

## Issuer diagnostic input projection

Only the display diagnostic may reuse a small immutable projection obtained
after the existing complete `_load` authenticates current, anchors and source.
Trading `eligibility`, refresh/publication and enrollment continue using the
original full validation path. Never cache a time-dependent valid verdict.

Each use requires a fresh native witness of all three exact records in the
caller's read-only repeatable-read snapshot. Bind physical server/database/
postmaster, user/session role, search path, transaction wrap epoch, relation
storage and catalog/column/type identities plus each row's key/tableoid/xmin/
ctid. Require an ordinary public relation without rules/RLS/inheritance, no temp
namespace, no assigned writer XID, origin replication mode and supported native
psycopg tuple/JSON decoding with superuser witness capability. Unsupported
contexts use the original complete load. Missing or changed rows invalidate.
Authenticate the full load under the same snapshot and confirm the witness
before retention. Never combine separate READ COMMITTED snapshots.

Retain at most four projections per process for an original absolute 60 seconds
under both wall and monotonic clocks, with bounded identity and projection size.
PID separation prevents inherited reuse. Hits cannot extend retention. Return
fresh dictionaries; recompute future-attempt rejection, source observation lower
bound and the minimum source/corroboration expiry for the supplied current time.
Corruption, replacement, rewrite, schema/role/server changes and clock reversal
must never supply a stale positive. Qualification includes native invalidation,
expiry/future, writer/unsupported fallbacks and executed guard falsifiers.

## Collector dependencies

Import only the selected ACCOUNT, FILL or ISSUER collection dependencies.
Preserve endpoint refusal before collector I/O, fresh connection rollback/close,
spawn isolation, timeout, cadence, rotation, incidents and notification semantics.
The common execution initializer and its broker restoration guards remain
unchanged. Do not replace spawn with fork or alter PAPER financial predicates.

## Delivery and acceptance

Document and seal the complete operational successor and exact installed local
predecessor without changing economic identity or widening an unqualified source
edge. Use targeted tests, native PostgreSQL and executed falsifiers. Install
through the existing backed coordinator only after qualification. Preserve
PAPER authority, canonical book/journal, UNKNOWN outcomes, backup policy and
PostgreSQL identity. Do not change VM limits, reclaim settings or global caches.

Repeat the logging-off quiet baseline separately from profiling and scheduled
shadow work, then the longer resource comparison. Report actual eligible
two-minute windows and Windows/cache memory behavior. If CPU remains above 0.5%,
state that explicitly and use the remaining measured work to choose the next
repair. Do not widen the automation lineage witness's recovery/event bounds.
