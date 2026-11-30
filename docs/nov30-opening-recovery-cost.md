# November 30 PAPER opening recovery cost

The opening monitor measured approximately 14.2 GB received by automation and
20 GB sent by PostgreSQL over 65 minutes. These are container counters, shared
by all requests. PostgreSQL did not have per-statement statistics enabled.
Repeated recovery callbacks took over 80 seconds while the same command was
working or disputed. CPU and memory rose during callbacks and fell between
them. The service containers remained healthy. These data establish repeated
work but do not assign all traffic or CPU to any individual query.

| Pacific monitor interval | Automation RX | Verifier RX | Shadow RX | Panel RX | PostgreSQL TX |
| --- | ---: | ---: | ---: | ---: | ---: |
| 05:44:33–06:20:33 | 0.6 GB | 2 GB | 1 GB | 21 MB | 3 GB |
| 06:20:33–06:30:03 | 0.1 GB | 0 GB displayed | 0.2 GB | 46 MB | 2 GB |
| 06:30:03–06:39:03 | 6.5 GB | 1 GB | 0 GB displayed | 51 MB | 7 GB |
| 06:39:03–06:49:03 | 7 GB | 1 GB | 0.3 GB | 43 MB | 8 GB |

These are differences between rounded Docker counters. A displayed difference
of zero can include traffic within the rounding interval. Automation received
roughly 13.5 GB after the bell. The panel's own CPU stayed below 5%.

The shadow service received approximately 1.5 GB and reached one CPU core.
Its six completed checks verified the same November 27 checkpoint, with zero
session lag and zero appended records. They followed the ten-minute deadline
for an unchanged proof. The verifier received approximately 4 GB, in rounded
Docker counter readings, and reached 831.4 MiB of its 1 GiB limit. This
service refreshes the financial dashboard proofs and gives foreground trading
priority. Both services reported zero cgroup memory-limit and OOM events.
The backup journal recorded 14 runtime chain checks in the interval. The base
backup completed at 09:08 UTC, before monitoring began. The two queued
verifier diagnoses are described in [opening status](nov30-opening-status.md).

A later 125-second sample on the same installed release observed about 1.5 GB
of automation input during recovery. The sampling method associates network
counter deltas with the most recently visible SQL on that container's client
connections. Concurrent requests and PostgreSQL socket buffering limit that
attribution. Independent PostgreSQL aggregates put the 31 historical
publication evidence documents at 50,165 bytes and their corporate-action
coverage payloads at 151,998,196 bytes of JSON text. An action-coverage
query joining those tables can account for a large transfer even though the
publication documents themselves are small.

For a concrete replay window of November 20 (exclusive) to November 27
(inclusive), the old combined lookup selected all parent coverage documents
twice, the current parent again (8,685,452 bytes), and two dated parent copies
(17,217,211 bytes). The new lookup selects each parent once. The measured
parent JSON text totals for that window are 329,899,055 and 151,998,196
bytes, a 53.9% reduction. This comparison excludes leaf records, protocol
overhead, and the other operations in a recovery callback.

For ordinary automated PAPER recovery reads, use the existing per-grant
sealed publication material scope already used by opening reads. A fresh
read-only connection checks its database snapshot or the pinned source
witness before consuming the two eligible immutable loader results. Mutable
control, lease, authority, broker identity and financial facts are read again
at their respective boundaries. Cancellation and submission never enter this
scope. A new recovery callback starts cold. The distinct LIVE scope is unchanged.

The dashboard only consults event detail on the plan scheduling and execution
to reconciliation edges. Read the states and time for every edge, with the
original detail on those two edges only. In this incident 28 historical
events already contained 2,971,187 bytes of JSON text, with 2,942,995 bytes
under cash correction classifications. The panel repeatedly fetched these
details, including old preparation and retry diagnostics, during full builds.
The financial journal and its independent lineage reader keep the complete
events.

An action-history window authenticates every declared publication's complete
coverage payload against its independent publication commitment. For a request
that also needs dated records, read the coverage and its requested child rows
in one database statement. Transport each coverage payload once and each child
once, bind each child to the parent's dated digest, and reject missing or
changed evidence. Keep the original chronological replay order. The caller
owns the result for that read only. This does not introduce a cross-callback
cache or a new economic identity. The installed 31 coverage rows contain
151,998,196 bytes of JSON text before per-date duplication.

Within a still-owned pinned action window, correction classification can use
the authenticated current coverage and the original days named by correction
markers. It still proves the current publication, receipt chain, old coverage
and correction-origin coverage before interpreting a marker. Cash entitlement
enumeration includes its first ex-date while validating coverage from that
date. A single-day cache miss checks the requested boundary only if it finds
a dated record, preserving the existing snapshot fallback.

Successive recovery callbacks run in different worker processes. Only a
current-generation, plan-bound dual PAPER recovery may reuse its signed
prepared-material file for the exact action interval. On a cold read, the
canonical reader verifies every full parent and requested child. On a later
hit, the reader proves its owned publication pin and the same bounded inventory
of publication, coverage and history row versions, database identity, role,
DDL/physical relations, and transaction-ID epoch before and after reading the
signed bytes. A changed or absent witness, oversized material or invalid
signature takes the cold path. The live publication and correction-origin
checks still run on each interpretation. For the installed November 30
interval the current coverage was 8,685,452 JSON text bytes and its 24 dated
history records totaled 146,807, within the existing 16 MiB signed file cap.

For small histories the single authenticated SQL read is cheaper than proving
the signed handoff. Use that direct reader when preceding coverage parents
occupy less than 4 MiB. PostgreSQL can report a toasted JSONB field's stored
size without loading its contents. Exclude the current parent from this
estimate because the signed file also contains it. The estimate only selects
the reading method. Both paths still validate the source, and eligible
handoffs still recheck their complete physical witness before and after
reading the signed material. A PAPER callback can use a read-committed
transaction, perform writes or commit while retaining its session-level pin.

In the existing isolated three-publication split fixture, the complete
historical action reader returned identical outputs. Its four SQL statements
became one, and libpq result fields fell from 22,054 to 7,666 bytes. Median
warm elapsed time over 22 read-only transactions per revision fell from
1.905 to 0.865 ms and client CPU from 1.155 to 0.378 ms. The first calls in
fresh Python processes took 865 and 863 ms, including initialization. These
measurements exclude broker operations and operating-system cold-cache tests.

The one-publication Alpaca fixture measured the opposite trade-off. Paying
for the signed witness took 39.2 ms on a repeat call, compared with 4.1 ms on
the installed reader. A private size calibration varied historical correction
source records while preserving the same verified current result. Median
direct-read time was 27.0 ms at 432,978 stored bytes and 69.4 ms at
1,081,836 bytes. A simpler fixture with 2,448,356 stored bytes of source-row
digests still favored the direct reader at 37.1 ms, versus 45.7 ms for a
signed hit. The 4 MiB threshold allows for that difference in payload shape.
In seven paired reads of the original tiny Alpaca fixture, the resulting
direct path took 4.14 ms on the first read and 3.92 ms on a fresh connection
for the repeat. Both took six queries and returned 1,708 bytes of result
fields. The unconditional signed path previously took 41.8 and 39.2 ms and
returned 156,741 and 155,038 bytes respectively. No signed artifact was
created for the small input and all three readers returned the same events.

The larger private fixture used two signed operational publications and a
4,896,356-byte stored predecessor. Its historical split produced the same
output digest on every path. Each sample opened a new read-only connection,
pinned the current publication, then timed the scoped action lookup.

| Reader | First lookup, ms | Repeat lookup, ms | Repeat client CPU, ms | Repeat SQL statements | Repeat result bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
| Installed | 179.1 | 183.6 | 100.1 | 8 | 14,698,280 |
| Candidate direct | 76.7 | 77.4 | 46.8 | 5 | 4,897,355 |
| Candidate signed recovery | 122.0 | 50.1 | 19.2 | 67 | 156,249 |

Times are medians of seven first/repeat pairs with warmed database buffers.
The signed first read creates the artifact. The repeat rechecks its signature
and independent database witnesses. Result-field bytes were measured separately
from timing and exclude protocol framing. The installed 31 coverage parents
occupy 57,864,485 stored bytes, of which at least 54,558,882 belong to
predecessors. The size threshold estimates work and its benefit depends on
the records and hardware. Transfer, CPU and wall time for a complete production
recovery callback remain unmeasured.

Preparation and execution already share signed structural work for the same
opening cycle. Recovery also rederives the shadow and sizing on each attempt.
After the callback validates cycle authority and pins the operational
publication, use the same material for a dual PAPER plan in the current
generation whose decision session is that publication's window end. An
adopted obligation, preflight without a plan, or a newer publication takes
the ordinary recovery path. Every cache read still checks its live database
witness and signature. New command, fill and cash evidence still comes from
the normal recovery checks.

At entry to PAPER preparation, execution, and recovery, an automated caller
needs two permissions on the same signed certificate. Use the existing
combined-operation verifier once per entry so the publication chain, receipt
chain and policy source files are read once. Both permissions and the grant's
certificate identity are still checked. Manual requests keep the single read
permission. Recovery retains its separately signed safety-read fallback, and
the broker guard still verifies authority independently before and after each
transport operation.

The PAPER grant check also used to load the control row once for the grant
binding and once inside leader verification. The leader verifier now passes
its freshly loaded control to the binding validator before checking the lease
against database time. A disabled switch, changed account or certificate, and
a stale fencing token retain their respective refusal paths.

The execution coherence check first obtains the canonical current publication.
That reader already verifies the rolling snapshot binding and manifest. Check
the publication chain for gaps after that verified read. Reloading the same
binding immediately within the same call added a second manifest read.
Recovery also borrows the outer automation callback's publication pin when
the same connection still owns it. Direct recovery and foreign connections
take their own pin. The pin's existing lock and publication identity checks
still run before borrowing.
