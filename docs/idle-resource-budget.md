# Idle resource budget for local PAPER

**Decision, 2026-12-06.** Qualify the redesign locally before PR delivery.
Success requires restart-safe ownership and real open/close/recovery tests,
under 0.5% of all 16 guest CPUs over an hour including ordinary backup renewals,
and sustained Windows headroom. The current measurement is 2.83% with no
WSL reclaim-eligible two-minute windows. Use a counters-only run for RAM
acceptance, with query-duration logging off and no forced cache eviction.

## December 9 follow-up on the traced quiet floor and renewal bursts

This backed local PAPER successor starts from the verified running release.
The owner permits omission of memory-blocked backup and restore tests for this
roll. Routine backups, WAL archiving, media checks, and PAPER trading guards
remain part of the operating system.

A SHADOW display inventory reuse check compares exact physical relation and
tuple versions for the cursor and publication rows that enter the existing
fingerprint, under one clean read-only repeatable snapshot. Use the original
row limits and predicates, preserve the exact digest bytes, and retain the
physical database, role, installed schema, transaction-ID epoch and
configuration identity. Unrelated commits and new connections may reuse a
matching inventory in the same process. Unsupported conditions, changed
inputs and exceeded limits use the ordinary canonical computation.

For the financial verifier's existing signed price slot, retain the original
full decode timestamp separately from the last complete byte scrub. A proved
identical current block and source witness can reuse that scrub for at most
30 minutes while the exchange is closed and at least ten minutes before its
next open. Verify bytes again when either clock, the witness, or the market
boundary requires it. Only a successful scrub can refresh its timestamp.
Preserve the existing complete decode deadline, hard child deadlines, and all
other verification work. The PAPER verifier's ordinary evidence schedule is
independent of this SHADOW price optimization.

Perform the database user's ID resolution, two write probes and two durable
target marker checks in one isolated pinned PostgreSQL helper. Use the
database user for WAL and container root for base data, and preserve marker
verification, write refusals and explicit provisioning. The status check
continues to reobserve the actual target, including after remount. A routine
pass keeps its existing lock, archive proof and ordinary publication cadence.

Reduce steady Docker launch frequency for the five already bounded
automation-profile application health commands from 45 to 90 seconds, with
the original startup cadence, deadlines, health commands and retry counts.
The independent service watchdogs and trading or alert deadlines keep their
own clocks. The installed PostgreSQL checker keeps its 20-second cadence.

A separately recorded local primary health cutover can extend a completed
application predecessor only when both immutable operation receipts agree
on the exact application image, durable system, original and new container
identity, and unchanged volume, command and prepared PAPER state. Pin each
record's bytes, observe the new primary through the existing backed
preflight, and retain the original receipts. This step does not create a
replacement financial activation.

## December 9 follow-up from the installed PAPER trace

Use the native PostgreSQL 16 readiness executable from the pinned image. Check
the same local TCP endpoint and user every 20 seconds in steady operation. Keep
five-second probes during a 30-second startup period and allow five consecutive
steady failures, for the existing nominal 100-second failure budget. The repository candidate configures both Compose paths. The installed primary
selects this policy through a separate qualified maintenance operation.

Share an exact SHADOW display subject within the same PostgreSQL visibility
snapshot. Read a small native witness before reuse. Require a clean read-only
repeatable snapshot, the same connection, role and database incarnation,
physical cursor/publication relation identities, and identical subject inputs.
An unsupported witness or changed snapshot uses the ordinary full inventory.
This is a display optimization. It does not renew a financial receipt, skip its
authentication, or authorize trading.

When the dashboard's composition is in a proved scheduled wait, sample its
committed input coordinates before repeating the full collection. Allow at most
60 seconds for a successful parked composition, still bounded by all the
original source, owner and market deadlines. Sample changes at most eight seconds
apart and wake on committed verification changes. Missing or changed coordinates,
clock reversal or the renewal reserve require the ordinary collection. Continue
the independent fast publisher's current checks and read-time validation.

Separate the SHADOW worker's native scheduling inputs from its prior health
receipt. Read the input witness before the full worker, including for a cold
start with no previous receipt. After a successful run, require the same input
witness, a newly written positive readiness record within that run, and a
current authenticated projection. Retain the exact projection and readiness
identities when resampling. A still-current previous-close projection may
defer ordinary full rechecks for up to four hours, with metadata checks at the
existing poll interval. The original projection expiry, ten-minute pre-open
boundary, and next scheduled acquisition still take precedence. Changes,
refusal, clock reversal, missing
readiness or unverifiable inputs return to the full worker. No new evidence
timestamp or financial authority is created by a scheduling sample.

Qualify ready and unavailable native probe results, inventory reuse across
unchanged snapshots and refusal after mutations or relation replacement, and
composition reuse, input changes and deadlines. Exercise cold SHADOW admission
and changed-input, pre-open and periodic boundaries with omission falsifiers.

## December 9 parked wakeups

In backed local PAPER, let a healthy scheduled dashboard composition live
for up to 60 seconds, bounded by every existing source deadline and owner
expiry. Compare small native versions of financial inputs, verification
receipts, account and backup evidence, alert health and the database before
deciding whether to collect again. Check for changes within eight seconds,
wake on committed verification changes, and reserve nine seconds for the
deadline fallback. Require matching versions across the original collection
before retaining it. Treat an unavailable observation as a request to collect.
A reused composition does not rewrite its clocks, receipt, or publication.
Its worker returns a separate unchanged result with the existing expiry.
Validate that result and the parked watch hint on both sides of the worker
connection before consuming either in the scheduler.
Authenticate a successful long composition within the parked ceiling, then
require its original source boundary and scheduled wait evidence again at
the consumer. A failure record keeps the ordinary 30-second ceiling.
The signed dashboard itself keeps its existing 30-second limit, ownership,
source verification, and market-boundary checks.

After a positive observation of released, parked trading authority and an
empty alert queue, wait up to eight seconds before checking the queue again.
Keep the existing sooner health deadline and normal delay when the state is
active or uncertain. Ready delivery and retry use the existing claim and
eligibility checks. A newly committed alert can wait for the next parked check.

Read a positively parked trading worker's database progress up to every ten
seconds. Reserve time before its scheduled wake and heartbeat expiry. Keep
the normal rate when active or uncertain, and count loss of observation from
the last checked parked state if a longer sleep preceded the failure. Retain
the configured callback deadlines. The supervised health reader continues
to take fresh observations on request.

Use the already qualified 20-second PostgreSQL probe for the separate
primary cutover when the current exact-image private restore is admitted
and passes. Keep backup verification, archiving and all trading boundaries.

## December 9 steady PostgreSQL and dashboard work

Qualify the same local TCP readiness probe on an isolated instance of the
installed PostgreSQL image. Invoke the bundled PostgreSQL 16 `pg_isready`
binary directly against `127.0.0.1` as the `sentinel` role, with a
five-second timeout. Compare the original five-second timer with a
20-second steady timer, five-second startup probes, a 30-second startup
period, and five retries. Use the [optional Compose override](docker-compose.sentinel-postgres-idle-probe.yml)
only for the separately qualified primary maintenance operation. Require actual restart
and recovery observations, including how long readiness takes to return.

The dashboard producer prepares and validates the exact new snapshot once.
Retain its original validity boundary and existing composition, owner and
revision fences. If the previous immutable receipt can still be retained,
skip encoding and signing a replacement. Otherwise publish the prepared
canonical bytes with the original signature and commit checks. An
independently received snapshot still goes through full authentication and
validation. Keep the final render check and its atomic review rollback.
Compare the new and original public envelopes, clocks, and signed bytes in
the installed publishing path, and measure the cost of a repeated refresh.

## December 9 parked verification costs

The installed close release's parked trace recorded two PAPER and two SHADOW
checks. Verification windows contained 76% of the verifier's CPU, and the
guest averaged 0.86% outside those windows. Ordinary PAPER records can change
while the SHADOW content subject stays fixed. Reuse the verifier's existing
bounded private checkpoint material across those changes by excluding only
the canonical PAPER namespaces that do not satisfy the foreign-lineage
predicate. Use the predicate from the canonical checkpoint reader, retain
unknown and lineage-shaped rows, and keep the pin, native versions, original
scrub deadline and fresh source checks. Overflow takes the canonical load.

The parked owner may retain its already authenticated, fresh completed PAPER
receipt after comparing its exact current PAPER subject. For an unchanged
subject it does not need the SHADOW inventory or account-append proof. A changed
subject still takes the existing rebase and exact publication path. The check
does not renew observation and expiry clocks or change trading authority.
Qualify ordinary and changed subjects, the foreign-lineage case, rollover and
proof expiry. Measure separate verifier and PostgreSQL CPU over matched parked
windows with ordinary verification and backup renewals.

## December 8 follow-up on parked operation

The verifier's issuer display may re-establish a 60-second projection after
checking SHA-256 of the full stored JSONB text of each of its three inputs in
the same native read snapshot. Capture the reference digests on a successful
full validation. Require the exact binding including takeover epoch, all native
row and database witnesses, and the intact projection on every reuse. Stop
using the original validation after ten minutes on either clock. A changed
input, reversed clock or unsupported context takes the full validation path.
Every request still evaluates source expiry and future-attempt time. Only the
display reader owns these facts. The shared composition read transaction may
also use the same per-transaction catalog proof as the coordinate readers.

The full local PAPER account display uses its owned read-only snapshot for
account selection, backup policy, runtime identity and issuer attribution.
Read the local binding once in that snapshot. The authority card owns the
certificate lifecycle and verdict. The local image card checks the actual
deployment artifacts against the configured image and revision. For an
inferred fee, authenticate its plan, baseline and broker observation once
and match that same set of proofs against the native cash ledger. Rebuild
from the next observation. No display read changes an evidence timestamp.

Backup publications, native cash flows, alert delivery and worker observations
can change independently of the financial revision counters. Continue to
sample these sources on full collections. A service heartbeat alone cannot
renew a financial observation or extend a backup proof.

Read the two diagnostic histories against one database and account identity
in the publisher's repeatable-read snapshot. Verify each scope's signature,
recorded metadata and expiry separately. Use the same bounded canonical
bytes for signing, authentication and parsing. A row without recovery has
only its own freshness deadline and any saved plan execution time.

Within one owned read-only repeatable snapshot, operational catalog checks may
share the database identity and DDL guard across components. Recheck the
transaction, session settings and effective role before reuse. Continue checking
each component's native object versions and the pinned catalog bytes.

A financial observer may reuse its owner's authenticated exchange-date record.
The first worker for a date obtains the close and previous session directly
from the canonical XNYS calendar in the dashboard verifier and publishes them into the owner's bounded slot.
Each child compares its own current instant with the boundary. Other dates and
unavailable hints go through the original calendar. Keep one finite spawned
worker per observation and load historical mirror dependencies on use.

Private staged acquisition disposal may amortize its checkpoint authentication
over a larger bounded set of rows. Keep the private pin locks, byte checks,
rollback, class deadline and market boundary admission. Space productive
passes in proportion to committed rows, up to four ordinary intervals.
Container health sampling must preserve each service's liveness decision and
startup deadline. The application-only installer preserves PostgreSQL.

## Collector admission and cadence

The December 8 post-close trace identified two costs in parked operation.
An account-status child needs the shared account snapshot validator. It should
load PAPER planning and recovery only if another operation needs them. Keep
the established refusal class, deadlines, fresh broker reads and child process.
During account observation, resolve the PAPER reservation reader only when a
candidate plan is available for the funded-basket check. Qualify the entire
account job in a clean interpreter with two fresh account reads and a durable
evidence row. Import timing alone misses dependencies loaded during collection.

The display of a freshly verified SHADOW checkpoint may synchronously read
its detached canonical state. Book and controller rows need the existing view
checks, ledger, holdings and the latest exact-session marks for held names.
They do not need a new serialization of every retained market series.
Use this path only after the verification that produced the current result.
Historical and other display inputs retain their existing serialization.
No borrowed state can be published as raw data or cached by the renderer.

Keep broker access in its established bounded child. A private persistent
read-only PostgreSQL session can reject empty PAPER fill work in the parent.
The same statement used by the child selects only the bounded rotating batch
of active orders and orders with an exact outstanding fill-notification
quantity. Aggregate receipt quantities as PostgreSQL numeric, preserving
exact comparison, client key binding, and the established notification
activation floor. A noncanonical or unrepresentable old receipt takes the
ordinary exact Python compatibility path. A changed binding, failed check or
uncertain observation cannot authorize a broker read or suppress work.
The child reselects current candidates before transport, and its existing
post-read binding and idempotent insert fence remain in place.

Maintain the 60-second account cadence during market or active/recovery work.
An established local PAPER account in an ordinary waiting or successful
cycle can refresh every 180 seconds outside the exchange and adjacent
preparation periods. Use a short current command/obligation observation to
return promptly to active cadence. Use actual exchange hours, the persisted
cycle deadlines and current command states. Treat missing schedule, unknown
state, connection failure, and a prior collection refusal as active. Keep
the ordinary ten-minute display expiry and independent fresh broker
reconciliation before any financial action. Keep the existing periodic fill
backstop for late or externally committed receipts.

The latest bound-account obligation must match enabled current automation
control, with the kill released and a retained PASS. A terminal BLOCKED cycle
from a prior control generation only allows quiet cadence when its recorded
terminal event confirms the block belonged to older authority. A current or
later blocking event still keeps normal cadence, including a block appended
to an older cycle by a newer owner. Missing or inconsistent block history,
concurrent nonterminal obligations and unresolved commands also keep normal
cadence. The collector makes these observations in the existing read-only
snapshot and sends no financial authorization to the broker child.

After a successful PAPER account observation, keep the ordinary 60-second
deadline until the first park check, due 30 seconds before it. Earlier process
heartbeats have no account scheduling decision to make. Between the ordinary
deadline and the 180-second parked limit, keep checking the current market,
commands and obligations at the existing 30-second interval. At the parked
limit collect unconditionally. A slow collection that consumes the initial
interval must run its due check immediately. The account job still performs
its own fresh reads, and fill work retains its independent lane.

## Health observations

Use 45-second steady Docker health probes for the five automation-profile
application roles. Keep five-second startup probes under the same health
commands, timeouts, retry counts and startup grace. The panel already probes
every 30 seconds. PostgreSQL retains its startup and ongoing readiness
checks. Application watchdogs retain independent active deadlines and
current health verdicts. A failed owner or an overdue callback cannot borrow
freshness from a responsive helper. A longer Docker sampling interval can
add up to 30 seconds to Docker's two-failure reporting time relative to the
30-second schedule. Readiness and supervised deadlines keep their own checks.

Increase the SHADOW supervisor's quiet heartbeat period from three to twelve
seconds after a worker completes. Keep the shorter period while an upstream
backup completion is pending, the existing hard operation deadlines, and the
bounded child that owns file status and drain acknowledgement. The SHADOW
health reader's pulse expires at 30 seconds.

## Host headroom

The December 7 trace measured 1,617,813 fresh Alpaca prices and 3,235,676
parent scans. The fourteen comparable monthly partitions in the prior and
current publication have different row counts and content commitments.
Refresh all source observations, including corrections. Reuse requires
identical content. For disposal, seek one extra eligible child using the
existing ordered and locked batch. If the extra child exists, defer parent
disposal. With no witness, retain the conditional database delete because
skipped locks can hide children. Keep the existing batch size, cursor and
fairness budget. Qualify exact multiples, locked children and the final
parent removal using real PostgreSQL.

For large operational Alpaca months, store freshly acquired prices in the
immutable part's authenticated canonical reference as bounded compressed
frames. The existing logged table, part lock, job binding, commit, backup
and retirement own the frames. A new manifest schema distinguishes these
parts. Each manifest still commits to the same canonical price rows, row
count, generation and provider evidence. Each read checks the bound
manifest and reference and traverses the original ordered keys. Preserve
row-backed parts, links, legacy sources and oversized input through their
existing path. A changed provider row always enters the new commitment.
The compact representation removes the per-price parent checks, WAL and
later row-by-row disposal for these months. Exercise mixed-format recovery,
corruption, source correction, equivalent output and bounded decoding
before enabling the writer. Check the production database and release
identity independently at activation.

Pair raw and adjusted Alpaca bars with one table of unmatched raw keys.
Validate the complete raw input first, then validate every adjusted record,
including unmatched and repeated keys. Keep duplicate detection independent
of whether a raw key has already matched. Convert repeated provider
timestamps once within a bounded, call-local cache. Preserve New York session
dates, field domains, missing keys, and the original session-then-symbol
output order for both equity and benchmark callers.
Bind the reviewed matcher module's exact bytes to the installed predecessor's
economic contribution. Any other source bytes retain their own identity.

For the backed PAPER matcher rollout, include the complete
`tests/scripts/test_sentinel_maintenance_reader_handover.py` suite in the
application qualification before building the image. The application receipt
pins that report's digest. When the reader tool runs from the same commit,
the handoff verifies the suite against that same report. Verify the reader
receipt as well as the six application containers after activation.

Preserve the installed economic identity only for the exact reviewed price
reader and its storage dependencies. Pin those source bytes independently of
the complete release inventory. Require the installed predecessor's economic
digest, private PostgreSQL round trips and ordered price commitments before
selecting this local release. An unknown reader or dependency must fail the
equivalence check.

Generate the final independent expected-key table from retained provider
observations for both formats. For framed months, read and authenticate each
bound reference before opening a COPY into the temporary expected-key table.
Apply the admitted instrument and start-date filters to its provider keys.
The candidate bar writer and the validation pass keep separate traversals.

Separate discretionary tooling from the running application and database.
Use an independently budgeted tooling slice for bounded private test
containers and diagnostic readers. Preserve the existing admission reserve,
durable failure evidence and per-container memory/CPU limits. Verify the
slice exists and is the actual parent before counting it as qualified.
BuildKit's daemon and service-started containers require separate accounting.

Use 2 GiB of available Windows RAM as the operating target. Qualify a 6 GiB
WSL ceiling first, with actual open/close and backup, restore and backtest
working sets. A physical backup client previously needed 2 GiB of charged
memory by itself. Select a restart window only after host/guest headroom,
pressure, swap, OOM and all of those deadlines pass the trial plan. If the
complete workload needs more memory, stagger discretionary work or move it to
another Linux host. WSL cache release remains an independently observed
outcome.

A settled intraday PAPER run may use the existing quiet display renewal timer.
Require the current successful run and completed cycle, the existing completed
history health proof, an empty next plan, zero active, working or uncertain
broker work, a healthy idle shadow worker and no active health conditions or
warnings. Limit this case to the run's exchange session, ending two minutes
before its calendar close. Missing evidence or a slow collection selects the
ordinary early renewal. Both timers use the original source expiry, the same
bounded collection and the same immediate invalidation wakeup.

The inventory reuse hint resolves its input relations using the same search
path as the canonical inventory reader. A temporary schema declines reuse
under the existing exact-schema guard and takes the original reader. The
optional hint must also work when the public counterpart is absent.
