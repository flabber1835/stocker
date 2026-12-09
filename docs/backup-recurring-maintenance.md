# Recurring backup maintenance (Step 1)

[Readiness workflow](readiness-workflow.md) lets activation reuse this owner's
exact current-image full receipt, proving its new state through archived WAL.
It adds no close-time backup trigger and does not change renewal or retention.

## Decision, recorded before implementation

Maintenance is a host job using the existing physical producer, exact-path
status verifier and full physical plus semantic restore drill. It is not a
strategy service and has no broker credentials or broker calls. The same
immutable Sentinel image supplies the filesystem retention worker; that worker
has no network and receives only the backup mounts. No Docker socket is added
to a financial runtime container.
It runs as container root with all capabilities dropped except `DAC_OVERRIDE`,
which is required to traverse/delete PostgreSQL-owned 0700 WAL namespaces.
It does not change their ownership or weaken the production reader grants.
Its own 540-second alarm bounds abandoned workers independently of the host.

`scripts/sentinel-backup-maintenance.sh` is the production entry point. A
single invocation performs one tick; `--loop` retries ticks every 60 seconds,
including failures. Install it as a DSM user-defined scheduled task, using the
same approved host account as manual backup/restore commands. Schedule a tick
at least every minute (or supervise the loop and schedule its restart). Host
scheduler installation, reboot persistence and notifications are NAS
qualification, not something local tests can establish. The scripts do not edit
DSM's private scheduler database. Supported Task Scheduler entry points are
documented by [Synology](https://kb.synology.com/en-us/DSM/help/DSM/AdminCenter/system_taskscheduler?version=7).
The optional loop has a separate per-target supervisor flock, so a boot task
and periodic restart task cannot accumulate loops. Each child tick releases the
ordinary backup lock between attempts. Prefer scheduled single ticks when DSM
should notify on nonzero job completion; a long-running loop requires separate
log/health monitoring and must not be treated as healthy merely because it lives.

Each tick now runs under the process/output bounds recorded in
[autonomous paper readiness](autonomous-paper-readiness.md). The default outer
deadline is 3600 seconds; `--timeout-seconds` can lower it for a qualified host
budget. Cancellation kills the tick's private process group. Missing or invalid
runtime selection returns failure even if directory discovery would find a
complete backup; the verified producer is required to establish selection.

The existing per-target host lock serializes ticks, manual backup and manual
restore across checkouts under that account. In addition, actual Docker
workers hold a persistent filesystem flock: producer and retention exclusive,
restore shared from copying through PostgreSQL shutdown. It is never unlinked.
This second lock survives a dead host/Docker client while its worker lives.
The restore worker has a finite lifetime. Target filesystem flock semantics
and the one-host/one-operator-account restriction must be qualified on the NAS.

Disposable restore containers, volumes and internal networks carry an explicit
`sentinel.restore-drill=v1` label. The recurring coordinator removes only
well-formed, labeled restore volumes/networks older than two hours that Docker
reports as unused. Active resources are never reaped. This recovers disk space
after a killed host skips its cleanup trap; Docker still rejects concurrent use.
Physical and semantic workers have their own deadlines, independent of the host.
Names include a random 128-bit attempt suffix as well as UTC time and host PID;
cleanup tracks successful resource creation so a failed name reservation does
not authorize removing an existing object.

The PostgreSQL 16 drill exposed a timing-dependent recovery check: plain
`recovery.signal` can automatically finish recovery at archive end before the
host checks `pg_is_in_recovery()`. The restore worker therefore sets the recorded
marker LSN as `recovery_target_lsn` with `recovery_target_action=pause`. The host
must see the marker while recovery remains active, then explicitly promote for
semantic validation. Archive-end timing must not decide acceptance.
This behavior is specified by [PostgreSQL 16 recovery targets](https://www.postgresql.org/docs/16/runtime-config-wal.html#RUNTIME-CONFIG-WAL-RECOVERY-TARGET).
Legacy explicit restores remain available; their unbound evidence cannot
authorize current-cluster retention.

## Renewal and recovery

### Recovery when backup media arrives after boot

Decision, 2026-11-27. The supervisor and each tick identify their existing
local lock from the canonical configured target path, including while that
target is absent. Lock naming creates no directory on the backup disk and
grants no media admission. The bounded tick owns the existing complete
physical target validation before selection, verification or retention.

A missing target discovered during that preflight produces a typed host
`PHYSICAL_UNAVAILABLE` failure at `HOST_MEDIA`, with `ENOENT` and no worker
or proof lock started. The same supervisor retries that observation after
1, 2, 5, 10, 20 and then 30 seconds. This scheduling continues when a prior
proof has expired or no proof exists. Its original publication and expiry
remain unchanged until a real successful verification publishes new evidence.

Malformed paths, symlinks, an unexpected mounted target, failed cleanup and
integrity errors retain their ordinary refusal and scheduling rules. The
maintenance loop keeps its single owner and finite tick/process limits.
Media arrival must recover through the normal target, archive, database,
image and restore-chain checks before the dashboard can report readiness.
Release delivery selects these host helpers through the existing qualified
maintenance-reader handover and keeps the single native service and its locks.

The shared-integrity coordinator gives completed retention and orphan
restore cleanup a separate durable deadline. Runtime-chain renewal and
continuity checkpoints keep their own clocks. See
[idle backup renewal and retention](idle-backup-renewal.md).

Use the cluster-bound runtime selection record; never discover a different
generation after a malformed selection. Read its bounded, nonaliased metadata.
The October 15 owner-approved policy renews daily in 09:00-12:00 UTC after a
minimum 12-hour interval, falling back at 24 hours, or early when inclusive WAL
reaches 8 GiB or the primary moves to a later timeline. The footprint uses
the primary's current WAL position, including unarchived activity. These are
early triggers, not a guarantee against arbitrarily fast WAL production.
The hard 16 GiB/1024-object runtime refusal remains authoritative. Reserve the
actual XNYS session and its preparation and close margins for foreground work.
Urgent WAL, timeline and base-age renewals can proceed during that reservation.
See [maintenance work admission and archive I/O](maintenance-work-qualification.md).
Deferral grants no new receipt or runtime authority. Restore workers are capped at half a CPU each.
See [the approved policy and integrity interval](paper-system-rehearsal.md).

During this window a routine renewal defers allocation and retention only. The
coordinator still performs the exact selected-base read-only chain check and
publishes genuine current-chain evidence on success. A failed check remains a
failure; neither deferral nor a live supervisor claims health. Storage identity
refusals are reported distinctly from insufficient physical capacity. Version-1
external scratch surviving a device renumbering uses the explicit guarded
[restart recovery](external-restore-scratch.md#restart-safe-ownership-recovery-2026-10-30)
before renewal; maintenance never edits or silently re-admits its owner record.

The existing alert dispatcher reconstructs one `BACKUP_RENEWAL_FAILED` warning
from the latest authenticated committed maintenance progress for the current
physical PostgreSQL system. It accepts only a typed `FAILED` renewal observation
from the current policy lifetime. The warning is deduplicated by system and
predecessor base across retries and dispatcher restarts. Newer progress or a
verified successor suppresses obsolete failure reconstruction; malformed or
foreign evidence grants no alert authority and cannot block unrelated critical
delivery. The warning identifies the base and directs the owner to the precise
maintenance journal refusal. No new host alert writer, service, schema migration
or acknowledgement is introduced. Renewal normally starts at 24 hours, so a
failed attempt becomes visible before the 26-hour dashboard objective expires.

A selected base with an exactly bound full semantic receipt for a different
immutable runtime also requires renewal, as specified in
[backup runtime transitions](backup-runtime-transition.md). Its old recovery
marker can predate the new executable's financial admission. Historical proof
permits only the successor allocation; current-image restore and retention
guards remain unchanged. A successor without a receipt retries its restore
without allocating another base merely because proof is absent.

After renewal, verify the exact returned path and re-read the selection. A
full restore must succeed before deletion. Persist a restore evidence row
binding the generation's metadata digest and immutable runtime image; old
unbound or physical-only evidence cannot authorize retention. A restart before
that row exists repeats the restore. A restart after it exists can reuse the
identity-bound proof, but must freshly validate the selected runtime chain.
After that exact-path verification succeeds, append its compact RUNTIME_CHAIN
observation to the operational evidence table before reporting maintenance
ready. The read-only status command supplies the verified interval, checksum
scrub, marker and cluster identity; maintenance validates their agreement with
its selected generation and primary geometry. A failed or malformed report,
identity disagreement or evidence write refuses the tick. This observation is
independent of trading callbacks and creates no additional backup or restore.
Unresolved preflight media, identity, clock, producer, restore or evidence
failures stop that tick without deletion. Failures during deletion preserve the
journal for guarded recovery. Scheduled retries do not silently repair corruption.

## Retention

The hot recovery target preserves the selected generation and the newest two
complete generations. Normally this is two bases; an older selected base can
temporarily make it three. It is not a daily/weekly historical archive. Keeping
every intraday renewal caused thirty roughly 11 GiB copies during acquisition,
and historical representatives also prevented pruning weeks of WAL. Research
datasets and backtest results are separate and are never retention candidates.
Completed metadata must be valid
and current-cluster-bound before an inventory can authorize deletion; unknown,
foreign, aliased or incomplete generations require operator disposition.
Inventory entry and aggregate metadata byte limits bound each worker.

At the start of a still-current tick, maintenance may prune using an existing exact-image full
restore receipt for the selected base, after freshly checking that base's chain.
Missing or stale proof authorizes no early deletion. An already expired base
must be renewed first; an old chain refusal must not block its replacement.
After renewal, the successor
still requires its own full semantic restore before further deletion. This lets
a healthy target reclaim obsolete copies before allocating another base and
restore, without weakening restore authority or journal recovery.

The producer reserves room for both its estimated physical copy and the next
isolated restore before creating staging; the restore entry point independently
checks its actual source size before allocating a Docker volume. Estimates allow
50 percent growth plus 1 GiB; a further 10 GiB remains free on each backing disk.
Allocations sharing a disk are added together. Under Docker Desktop/WSL, checks
use the actual Windows drives backing the distribution and Docker data VHD, not
their virtual filesystem free space. Unresolved backing paths or unavailable
capacity refuse allocation. These are admission estimates, not reservations
against unrelated applications or arbitrarily rapid growth. No automatic host
restart or VHD compaction is performed.
WSL host scheduler jobs resolve their own distribution through `WSL_DISTRO_NAME`
or the current root's `wslpath` UNC identity. An unresolved identity fails
admission rather than guessing the default distribution.

Production Compose services rotate Docker diagnostic logs at 10 MiB, keeping
three files per container. Signed evidence, financial journals, subscriptions
and research data are not log-cleanup candidates. Existing rolling feed cleanup
and bounded source caches remain authoritative for market-data retention.

A durable deletion journal records candidates and the identities of every
protected base before any rename. Move each obsolete base to a reserved
quarantine name and fsync the parent before fd-safe recursive removal. A
restart validates the journal and protected identities before resuming; it
never treats a half-deleted directory as a healthy backup. Only one journal
exists, and selection changes cannot authorize deleting its protected bases.
The journal retains its observation time; a clock regression blocks resumption.

After base deletion completes, freshly compute the earliest **Start-LSN** over
every manifest WAL range of every remaining base. Only if all ranges use one
timeline may retention remove matching current-cluster WAL segments strictly
before the segment containing that minimum. Keep the boundary segment, other
timelines, every timeline-history object, backup-history file and unknown name.
Delete a segment and its checksum sidecar idempotently. Mixed timelines retain
all WAL until a separately reviewed cross-timeline policy exists.

This follows PostgreSQL's requirement to retain the WAL needed by retained
base backups; `pg_verifybackup` alone is not a successful restore drill.
See [PostgreSQL 16 continuous archiving](https://www.postgresql.org/docs/16/continuous-archiving.html).

## Acceptance and qualification

Local acceptance must exercise renewal/no-renewal, exact successor verification,
restore evidence identity, failed/physical-only restore, restart on both sides
of publication, real filesystem journal recovery and bounded-generation/WAL
boundaries with an independent expected set. Falsifiers must kill disabled
renewal, proof, protected-base and WAL-floor guards. Run real process-lock death
tests and PostgreSQL physical tests; simulations do not establish deployed
filesystem, throughput, free-space, scheduler or notification guarantees.

NAS handoff must install the schedule, retain scheduler configuration and image
identity, demonstrate renewal before the horizon limit under measured load,
reboot/restart recovery, bounded hot recovery policy, interrupted deletion,
successful full semantic restore and operator-visible failure. Failure or
missing evidence keeps Step 1 deployment qualification/economic certification
open. Maintenance never marks provider or historical replay gates complete.
