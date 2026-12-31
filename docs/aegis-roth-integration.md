# Roth operating qualification, releases 5.11 through 5.14

[Release 5.15](aegis-roth-paper-pricing.md) supersedes the latest-quote
requirements and versions the synthetic recovery format. The stored
historical packages remain unchanged.

This is a held installation. The only account network operations are the reviewed
GETs. Keep the 5.5 HOLD, the existing one-use opening claim and the immutable
5.9 files. Never run the opening again. No change to portfolio selection, model
history, the exposure controller, the account or the user's login. Activation,
its order transport and the live funding mandate need a separate owner decision
and review. A diagnostic pass confers no authority.

## Evidence and execution

5.11 replaces the action of the existing five-minute Session job after draining
it. Keep the original release pinned and recheck its bindings every run.
Reject a change in boot, source, selection or hold and revoke stale P&L.
Project the sealed Shared generation in a network namespace with loopback only.
Pass the account reader only the identifiers, dates and exact raw closes
it needs for evidence.
It sees neither journal modules nor an order interface. The diagnostic receipt
contains allowlisted categories and counts. Missing evidence of spendable funds
always blocks execution. The session display has an independent evidence rule.

5.12 converts a validated model and independently reconciled, complete inventory
to an immutable fractional opening plan. Match permanent IDs, broker UUIDs and
symbols. Require prior exposure and exact position continuity after formation.
Use Max episode allocation, preserve continuing quantities on unchanged exposure,
retain shadow cash and enforce the smaller of authorized capital and marked
equity. Refuse unrecognized holdings, unsupported band trims, missed admissions,
dust entrants, incomplete funding and ambiguous corporate actions. Fractional
flooring, per-order headroom and posted funding follow the held safeguards.
Do not sell for the sole purpose of extracting cash above the approved cap.
Recheck inventory at the opening and after sales using the same close. Never spend expected proceeds.
No inference of settlement, limited margin or real allocation authority.
Use a separate PostgreSQL journal per binding. Recover by original identity
only. The wire adapter in this release is isolated from the credentialed reader.

## Operations and recovery

5.13 separates observation from the operator stop. A stop is persistent. The
operator can request it even when trading is already disabled. Observe and
reconcile pending work while stopped. Do not clear a stop during recovery.
Seal a full account journal with its immutable binding, market checkpoint,
predecessor digest and event coverage. Verify independently retained pins before
restore in an empty private database. Block rollback, gaps and changes of
identity. A restored writer remains fenced. Reconcile ambiguous effects before
a separately reviewed release. The NAS format is unencrypted, with restricted
access and SMB protection. Do not include credentials or distribute it as Shared.

While unbound there is no real account journal to publish. Publish a separate
small operations receipt per verified generation after the offline drill, with
no balances, account identifiers or synthetic fills. Read it back separately
from Shared. A receipt is evidence of a drill only. Report the difference
between a missing journal and a verified journal. Any future real writer must
create a durable recovery point after each stage and prove continuity against
a separately stored latest checkpoint. An old backup cannot prove no later
requests were made.

Use the normal timer for observation and to exercise the held path within the
regular opening window. Publish redacted status, freshness, funding and incident
categories separately from general host health. Do not reconfigure external
notification destinations or represent successful observation as trading.
A missed opening must never trigger late execution.

## Qualification and handoff

5.14 replays the exact selected generation. The private drill uses a distinct
synthetic UUID, simulated clock, artificial balances, a synthetic wire peer and
temporary local PostgreSQL with no TCP listener. Never transfer provider
credentials, balances or a live order transport into that process. Qualify the
journal, reconciliation, stop, archive and held restore together. Repeat when
the generation or boot changes and in the opening window. Cache no balances.
A failure invalidates the qualification. The public state always remains held.

Before activation verify the independently collected close and matching NAS
restore, application startup before sign-in after an owner-operated reboot,
real in-window read evidence, observed settlement and obligations, exclusive
ownership, actual allocation limit, identity and role, incident and alert
delivery, writer fencing and recovered state. Record evidence separately from
the simulated readiness result. None of these checks lifts the hold.
