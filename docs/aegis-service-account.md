# Aegis Max 5.1 • Dedicated Windows identity

The original Dell installation remains authoritative during commissioning.
Keep the [signed-in rollback](aegis-unattended.md) for the original display,
monitor and backups. Preserve the existing Ubuntu supervisor. Do not change
Microsoft sign-in, Hello, the owner's saved credentials, Codex or system
security policy. No desktop automatic logon. No LIVE operation.

## 1. Qualify the boundary first

Use one local standard Windows account named AegisSvc with its own profile.
The owner supplies a new, independent password to Windows locally. Never
reuse the personal password or put a secret in a command, log, receipt,
repository, environment variable or configuration file. Do not grant local
administration. Refuse collisions with existing users or tasks. Pin the new
SID independently and recheck it, the local machine, profile and group
membership on every commissioning run. Never reset an existing password.

Commission with a separate, limited, password-backed Task Scheduler job.
The job runs on demand and at boot, ignores concurrent starts and has a
bounded timeout. It must never invoke a production task, issue a heartbeat,
bind the dashboard port, publish a NAS object or access a broker. Install
reviewed code and a copy of the existing destination pin in an administrator
controlled directory with read and execute access for this SID only in
addition to administrators and SYSTEM. Keep private writable state separate.
Do not accept script arguments for commands, shares or alternate identities.

Use the dedicated NAS principal from its own Windows profile. The first
test must validate the existing SMB transport, exact remote directory and
pinned identity. A failed connection leaves the candidate unqualified.
Do not learn a replacement pin. Verify access to an existing generation
by digest against independent local evidence. Report only coarse status,
timestamps and counts. On-demand success is preliminary. A separate owner
reboot test must show a new successful run before desktop sign-in.
Retire only the qualification task after commissioning. Leave the original
schedule intact until the actual switch.

### Windows procedure

Use the exact reviewed package in 64-bit Windows PowerShell 5.1 on AC.
Run service_account.ps1 with -Operation Check first from the original
desktop. This validates the latest full and split receipts, available names
and the proposed scheduler definition in memory. This release supports the
dedicated home share ending in home\AegisMaxBackup. No listing of secrets,
domain account, interactive desktop at boot or policy edit is required.

For installation elevate as that same desktop owner. Use -Operation Install
with -NasUser and the dedicated NAS username. Enter the new local AegisSvc
password in the Windows dialog and retain it separately. Then enter only
the dedicated NAS password at the Windows cmdkey prompt running under the
new profile. Do not supply passwords on the command line. The probe starts
disabled, uses a two-minute boot delay, requires AC and reads an existing
snapshot with a five-minute limit. A failed manual run disables its trigger.
The proof stays pinned to that immutable snapshot throughout qualification.

Inspect the last run time and result for Aegis Max qualification. Zero
means the pinned file matched through a protected connection. Codes 31,
32, 33 and 34 indicate setup, identity, connection and archive failure
respectively. Code 30 means installer review is needed. -Operation Test
rechecks the existing job. -Operation Disable stops future probe runs.
Only use -Operation Enroll with -NasUser for a disabled, completely
registered job after checking the saved SID. It prompts for the existing
local password and opens the same dedicated NAS prompt. Calendar the local
password rotation and task update before expiry.

On interruption before registration, leave production alone. Record the
new local SID, creation event and exact files as evidence, check the task
is absent and disable only the newly created account after independently
confirming that SID. Do not repurpose a colliding account, delete a profile,
replace the owner credential or rerun Install over partial state. Resume
only after reviewing the partial state and its identity.

## 2. Recover on an isolated host

Use a clean service-owned WSL2 Ubuntu registration. Never clone, boot or
share the armed disk. Preserve the Linux account, numeric ownership, runtime
paths, PG16 private sockets and approved release hashes. Verify disk headroom
before import or restore. Keep startup, timers, broker bindings and network
submission disabled in the candidate. Do not inherit personal credentials.

The only Windows stage exception in the Linux archive reader is the sibling
stage of a canonical installed release under the installing Windows profile.
Derive it from the exact installed module path in
/mnt/c/Users/<profile>/AppData/Local/AegisMaxBackup/app-<40 lowercase hex>/rebuild/aegis_backup/.
Reject aliases, alternate roots and malformed components. Outside an
installed release grant no such exception. Keep all Windows ACL, path,
no-link and file checks and all Linux private-mode checks.

Use fresh [full](aegis-invested-backup.md) and [split](aegis-shared-archive.md)
detached restores with the same source, independent digests and lineage.
Require the same accepted tip, closed journal, replay and recovery HOLD.
The temporary database is disposable. Neither recovery tree is an install.
Provision and verify the separate research and collector inputs independently.

## 3. Switch support services

Stage role-specific packages with new private directories. Re-render the
Linux view and health destinations together. Prove the new route and
monitor in isolation with no real pings. Check both scheduled backup slots,
retain pin and receipt history and preserve monitor watermarks. Pause old
writers and wait for exits before transferring each role. Per-profile file
locks do not exclude the other account. Never run two publishers or allow
two heartbeat senders to mask an outage. Preserve the owner's original task
definitions. Restore them only after stopping the replacement. Keep remote
access separate from Aegis.

## 4. Transfer PAPER authority separately

Follow the invested recovery contract. Require a separately reviewed switch,
owner approval, a fresh post-close comparison and a verified fence on the
old host including boot and retry paths. Reconcile the same mandate,
grants, command identities, cash, fills, positions and open orders.
Unresolved, unknown or newer activity blocks transfer. Keep the candidate
held until this review completes. Never start an opening as a test. After
any new command, reconcile again before considering rollback. Never restore
an old snapshot over a newer journal.

## 5. Acceptance

After explicit reboot approval, verify signed-out startup, a single active
engine, actual phone access and fresh PAPER state, heartbeat delivery and
both scheduled backup slots with independent full and split recoveries.
Check personal sign-in separately. A manual run cannot certify these gates.
