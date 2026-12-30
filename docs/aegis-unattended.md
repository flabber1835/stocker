# Release 5 • Unattended Dell and automatic portable backups

The [5.1 account commissioning procedure](aegis-service-account.md) keeps the
original tasks in signed-in mode during qualification. Do not reapply the
personal account background logons as part of this migration.

## Decisions

Keep the existing Windows boot supervisor, single Ubuntu instance, lingering
Testudo user manager, enabled timers and on-demand PG16. Preserve the
interactive owner's WSL registration and private file ACLs. Leave all PAPER
mandates, claims, opening windows, schedules and incident holds in place.
Startup cannot authorize orders, catch up a missed opening, change accounts,
or clear a hold. Never enable desktop auto-login.

Run the limited Windows dashboard and external monitor in background tasks
under the same Windows identity. Include startup and repeating triggers,
ignore overlapping starts and keep the two-minute display retry and one-minute
watch poll. Keep the loopback binding, Tailscale Serve and existing restricted
Node actions. Check unattended Tailscale and Linux heartbeat freshness. Run
the weekday backup under the same owner with network-capable batch logon,
using the existing pinned NAS principal and transport. Supply any required
Windows account password locally to Task Scheduler only. No credentials
in deployment files, command lines or logs. Do not change machine-wide
security policy. Keep the two Pacific slots at 08:20 and 17:10 and never
start an unscheduled backup merely because Windows restarted.

## Backup publication

Continue the complete invested backup and detached restore to the existing
dedicated NAS folder. Also consume the exact full NAS readback with the
independent source digest and lineage. Run Release 4 split in isolated Linux
using the existing private stores. Publish only the selected generation.
Separate Shared, Accounts/PAPER and Historical on the NAS. Store unencrypted
immutable files through the existing authenticated encrypted SMB connection.
Allow no account or source-research files under Shared. Verify exact bytes on
each reuse. Reject conflicts and leave original backups intact. Keep daily
pins, verified shared frames and receipt, and the corresponding account
frame and receipt. Commit each receipt last. Shared publication can succeed
even if the invested account cannot be verified. A blocked account or split
failure must remain visible. Never delete prior generations automatically.

Seal the independently verified historical v7 inventory once in its own
Aegis frame, fetch it and verify the original inventory in a detached private
directory. Preserve this off-host copy outside daily processing. Do not execute
its contents. Keep independent receipts locally. Daily transfer stages are
private and unique. Retain failed evidence, clean only verified current
temporary files and enforce free-space checks. Require successful full and
split publication for the matching generation before a Healthchecks backup
success. A failure of either never signals success. Keep the existing
independent heartbeat and missed-slot deadlines.

## Commissioning

Qualify with disposable tests and a real isolated readback before the owner
reboot test. Inspect AC sleep and hibernation and report unresolved firmware
dependencies. Verify background execution and unique tasks. Do not reboot
during installation. With separate owner approval test an unattended reboot
outside sensitive windows. Verify each dependency, remote reachability,
heartbeat, scheduled backup receipts and normal scheduled PAPER behavior
while signed out. A manual rehearsal cannot certify unattended boot.

Use local Pacific weekday triggers without a fixed UTC offset. For the two
local Node processes use the same owner's limited noninteractive logon with
an indefinite time trigger. When registration permits a boot trigger, use
it as well. A repeating trigger must work independently of logon. Verify
actual HTTPS operation under the task identity. Do not use a passwordless
S4U token for the NAS task. Preserve the original task definitions for
rollback before any change. Restrict deployment and rollback to this owner.

Hold the existing Windows operation lock across full publication, readback,
drill and portable verification. A failed full drill may only attempt the
market portion from a digest-checked readback. Never qualify the account
through that path. Never block the full upload on portable availability.
Fetch the published portable files into a fresh private directory and run
independent recovery before issuing the generation's local split receipt.
Keep separate local receipts for the full and portable checks. Reject late,
inconsistent or missing receipts in the watcher. Commission existing verified
backups and the historical copy separately without modifying scheduled status.
Preserve historical bytes as one unencrypted frame named by SHA-256. Retain
the verified digest independently of the NAS.
## Operator procedure

Use the same Dell owner, Pacific time and 64-bit Windows PowerShell 5.1.
Install exact reviewed Git blobs in new owner-private directories below
`%LOCALAPPDATA%`, retaining the prior revisions. Use
`AegisMaxBackup\app-<merge sha>\rebuild\aegis_backup` with its Python
dependencies, models and tools, and `AegisMaxWatch\app-<merge sha>` with
watch.mjs, network.mjs and backups.mjs. Leave the dashboard package in
place. Keep the reviewed Ubuntu runtime, private archive stores and
[Release 4 inputs](aegis-shared-archive.md) separate from the package.
Treat NAS data as untrusted. Do not load executable code from it.

From the new backup script directory outside both scheduled windows:

1. Inspect each of Display, Watch and Backup with
   `./unattended.ps1 -Task Watch -Mode Inspect` (substitute the role).
   Use `-DryRun` before any registration. Check the desktop user, time
   zone, task owner, restricted actions, free space and actual NAS access
   using `./commission.ps1 -Action Check`.
2. Once per historical inventory run `./commission.ps1 -Action Historical`.
   Keep the resulting historical receipt independently. To qualify an
   existing full backup, run
   `./commission.ps1 -Action Split -Generation <verified filename>`.
   Both commands require successful detached verification. Failed stages
   remain private for inspection. Only verified generations are usable.
3. Apply `./unattended.ps1 -Task Backup -Mode Stage -Revision <merge sha>`
   then stage Watch. Stage preserves logon type. For the monitor and
   dashboard apply `-Mode S4U` with their respective roles and the same
   revision. Check a fresh poll, outbound heartbeat and restarted display
   listener under the background task. Use `-Mode Password` for Backup
   from the owner's desktop. Enter the Windows password in the native
   dialog only. Repeat after any account password rotation. Verify the
   resulting task definitions and next run times.
4. Require a successful background backup, actual NAS fetch and recovery
   drill, separate local receipts and normal monitor progress. Verify
   scheduled slot acknowledgement at the next applicable run. A manual
   backup outside the window cannot satisfy the slot. For rollback use
   `-Mode Rollback` on Watch before Backup and the same revision on each
   affected task. This restores the first saved definition for that
   revision. Recheck process ownership, reachability and upcoming slots.
   Do not remove any backups or change trading state during rollback.

### Working from a replacement host

Keep trusted SHA-256 pins and receipts independently of the NAS. Copy
the selected Shared files and, only for the same account, Accounts/PAPER
to separate private Linux stores with private files and original names.
Follow [detached recovery](aegis-shared-archive.md) using the selected
shared digest and lineage plus source and account digests for an account
restore. No other account may inherit that journal. Historical is a
separate frozen input collection. To check it, fetch its named frame to
a unique private `stage/fetch-<32 lowercase hex>.aegis` and use the
isolated worker's `verify-history` with the independent digest. That check
discards its temporary extraction. It is never a daily trading input.
