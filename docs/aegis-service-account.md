# Aegis Max 5.1 • Dedicated Windows identity

The original Dell installation remains authoritative during commissioning.
Keep the [signed-in rollback](aegis-unattended.md) for the original display,
monitor and backups. Preserve the existing Ubuntu supervisor. Do not change
Microsoft sign-in, Hello, the owner's saved credentials or Codex. The
installer cannot change machine-wide security policy. A separate operator
decision is required for the dedicated batch grant below. No desktop
automatic logon. No LIVE operation.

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
reviewed code and a separate qualification proof in an administrator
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

### Distinguish the Windows session from the NAS account

WNetGetUser can report the local Windows logon behind the connection.
The owner's mapping identity may therefore differ from the one expected
on the service account, even with the same NAS account. By default retain
the owner's expected identity. For an explicitly approved fresh read-only
trial use -UseServiceIdentity with -Operation Install only. Before connecting,
derive the exact expected Windows name from the fresh local AegisSvc SID
and verify its reverse translation. Use SHA-256 of its UTF-8 bytes in the
trial proof. Do not accept a name from the network, change case, attempt
another identity on mismatch, or modify the original backup destination.
Keep the SID, UNC path, snapshot name, size and digest checks in both modes.

For an already registered probe this is a separate owner-approved
administrative action while disabled and idle. Match every field against
the original independent receipts and service SID, preserve the prior
proof privately, atomically replace only the trial identity and verify
permissions, the unchanged owner pin and a new successful manual run.
No installed task can rebind itself. Access to the pinned bytes proves
read access only. Independently check the authenticated user on the NAS
before authorizing publication or changing the production backup setup.

### Windows procedure

Use the exact reviewed package in 64-bit Windows PowerShell 5.1 on AC.
Run service_account.ps1 with -Operation Check first from the original
desktop. This validates the latest full and split receipts, available names
and the proposed scheduler definition in memory. This release supports the
dedicated home share ending in home\AegisMaxBackup. No listing of secrets,
domain account, interactive desktop at boot or machine-wide policy edit is required.

Create the local user disabled. A password supplied at creation can leave
the local account's PasswordRequired flag false. Check the fresh SID, name,
local identity and non-administrator status before any correction. If needed,
use the Windows System32 net.exe account switch /passwordreq:yes for
AegisSvc only. Re-read the disabled account, require the same SID and flag,
and stage the package while disabled. Enable that SID immediately before
registering the disabled task. If registration fails, disable that SID again.
All later checks still require an enabled account with a required password.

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

The manual probe must report a fresh run. If the last-run timestamp has
not advanced and the task is neither queued nor running after 30 seconds,
stop waiting and disable the probe. Queued or running work remains subject
to the six-minute observation limit. Never count an earlier success.

If Windows Security event 4625 records logon type 4 and status 0xC000015B
for this SID, Windows denied a batch logon. Successful password validation
can coexist with that denial. Leave the probe disabled and keep the
password unchanged. Confirm the task identity and inspect effective batch
logon rights, including inherited group denials. An explicit denial blocks
commissioning. Never override a denial. If only the grant is missing, a
separately approved administrator action may grant Log on as a batch job
(SeBatchLogonRight) to the independently verified local AegisSvc SID alone.
The installer never changes these rights. Preserve all existing assignments,
record the change and verify the effective right before repeating the
manual probe. Remove only that added grant if the trial is rolled back.

On interruption before registration, leave production alone. Record the
new local SID, creation time and exact files as evidence, check the task
is absent and disable only the newly created account after independently
confirming that SID. Do not repurpose a colliding account, delete a profile,
replace the owner credential or rerun Install over partial state. Resume
only after reviewing the partial state and its identity.

For the interrupted first installation only, an administrator may complete
registration manually with explicit owner approval. Require a fresh preflight
showing absence before creation and match the independently captured SID
from the interrupted installation to the administrator's before and after
account metadata and exact creation time. Corroborate with Windows Security
event 4720 when available. If Windows did not record it, rely on the matched
evidence above without changing audit policy or requesting another prompt.
Require the exact local AegisSvc identity, disabled, never logged on, a
standard Users member with no administrator membership, and no profile,
qualification directory or task. Stop on any mismatch. Check the backup evidence
again. Require the account password flag as above. Request the existing
password in the local Windows dialog, recheck the SID and all preconditions
after the prompt and validate the credential through Windows registration of
the disabled task before enrollment. Never reset that password. Use the
reviewed staging, registration and verification functions under the original
elevated desktop owner and disable the pinned SID on registration failure.
This exception creates no installer path for adopting an existing account.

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

### Release 5.2 isolated rehearsal

Use a separate on-demand batch task for the existing qualified standard
account. It has no triggers and no role in startup. The administrator
stages a fixed, read-only package and a single approved recovery point.
Check the source against the independent verification record and the
owner's matching full and split receipts. Fetch only named artifacts,
using the existing authenticated SMB connection from the owner profile.
Authenticate the kit and guide before use. Derive the selected split file
inventory from the pinned local archive and verify the actual NAS copies.
Do not publish, issue pings or give the candidate any broker configuration.

Import a verified Ubuntu 26.04.1 amd64 WSL image as a separate WSL2
distribution named AegisRecovery52 in the service profile. Reject existing
registrations or destination data. Reserve 30 GiB on the host before
staging and again before import. No global WSL settings or shutdown.
Build the import tar offline from the pinned image. Drop the first-login
configuration, disable systemd, interop, drive and fstab mounting and
embed only the approved files under a new fixed root. Never extract the
Ubuntu image to the Windows filesystem. Bind the sealed tar and reviewed
worker scripts to the administrator's expected hashes before registration.
Do not enable the candidate by default or change the owner's default.
Use an explicit distro name on every launch, terminate only this candidate
after the run and require a fresh result in the service profile.
Run the detached worker as stocker-testudo (uid 1002) in a fresh network
namespace without external interfaces, with a clean environment and
isolated Python. Use only the independently pinned kit for runtime, PG16
and recovery modules, plus the reviewed rehearsal entry point. Keep the
kit separate from the recovered evidence. Reject a production tree.

Require a new full extraction and a retained split restore, each with
HOLD, verified receipts, the same source, lineage, expected close and
opening, no attention flags and no active databases. Compare replay proofs
for every book, history, strategy decisions and exposure. Compare the
account evidence, mandate, physical PAPER dump and logical database proof.
Report only non-sensitive summary fields. Never contact a broker to
qualify the candidate. This proves parity at capture, not current activity.
The frozen research sources remain separate from the daily recovery and
require their own verification. The collector evidence in the capture
does not install or activate acquisition. Retain the two held trees for
inspection. Remove the one-time task after it exits. Partial imports or
failed verification require inspection before any retry. Never fall back
to the owner's Ubuntu or overwrite a previous recovery.

#### Dell rehearsal procedure

Use the reviewed source in a new private directory and an independently
verified copy of the 30 December 2026 record. This drill pins the
c692440f9 kit and the amd64 26.04.1 WSL image from the
[Ubuntu release checksums](https://releases.ubuntu.com/26.04/SHA256SUMS).
Do not source any command from the share. Keep the workspace at
`%LOCALAPPDATA%\AegisMaxRehearsal` owner-private. Preserve the approved
record as `verification.txt`. Do not put any artifacts into Git.

1. As the original Linux backup owner in the clean backup environment,
   run the reviewed `rehearsal_selection.py` using isolated Python with
   `-IB` and four positional pins in order (shared, account, source,
   lineage). Save the resulting JSON privately as `plan.json`. This
   selects existing local archive references without initiating a backup.
2. Outside the backup windows, in the original Windows session, dot-source
   `service_account.ps1` then `rehearsal_fetch.ps1`. Hold the existing
   exclusive operation lock while calling `Save-AegisRecoveryInputs`
   with absolute paths to verification.txt, plan.json and an absent
   `inputs` child. Release the lock even on failure.
3. Run `python -IB rehearsal_image.py` with absolute paths to the verified
   Ubuntu image, private workspace and absent `recovery52.tar` there.
   Keep the printed digest independently. The import image contains private
   unencrypted portfolio data. Use a 34 GiB free-space minimum for assembly.
   This release bounds the kit to 128 MiB and individual frames to 512 MiB.
4. Stop until the owner is present. Check the approved digest and package
   files again. As the same elevated owner use interactive 64-bit Windows
   PowerShell 5.1 to run `rehearsal_install.ps1 -ImageDigest <approved digest>`.
   Enter the existing service password only in the Windows credential
   dialog. Require the successful 5.1 probe from this boot. On failure
   retain the evidence, inspect any residual task, staging and registration,
   and never register again over an existing candidate.
5. Require verified status, both holds and the independent close and opening.
   Check that the job was removed, the candidate stopped and all original
   tasks, dashboard, heartbeat and database are unchanged. The service
   profile's `AppData\Local\AegisMaxRecovery52\result.json` is a summary,
   not authority to switch accounts. Keep the independent digest with
   the rehearsal report. Retire staging copies only after verification.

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

Follow the [Release 5.3 transition](aegis-support-services.md) for role
isolation, the Linux backup handoff and the separate commissioning checks.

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
