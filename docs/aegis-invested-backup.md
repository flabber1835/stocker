# Release 2 • Aegis Max invested PAPER recovery

The [portable archive](aegis-shared-archive.md) can split a verified
generation for detached recovery. Keep this full backup procedure in service.

The first acceptance case is loss of the trading computer after a verified
PAPER opening. Preserve a self-contained recovery point on different storage.
Restore it in isolation, reproduce the last accepted close and reconcile the
invested journal. A restore never grants permission to trade. The original
[incident procedure](aegis-incident.md) governs a real cutover.

## Scope and trust

Use a separate tool under `rebuild/aegis_backup`. Deploy it from a reviewed
Git tree matched to the installed daily and PAPER pair. The trading packages,
model, timer units, command claims, notification handling and broker mandate
are unchanged. There is no automatic failover, order path or second opening
worker. A failed backup or restore cannot rewrite either journal or clear a
stop. External outage detection and a live account are separate decisions.

The Linux process runs as the isolated Testudo owner with the existing
interpreter. It reads the verified mandate and both application digests,
including the service binding, under the installation and writer locks.
It requires complete, matching active and retained history and market
contexts, a verified seed, first action boundary and original v7 snapshot.
Keep the latest sealed Testudo archive and its independent pin, including
the collector inventory and receipts. Its own shadow decision can lag Max.
Report that date separately and check that the accepted Max receipts are
present. Preserve both histories without editing either one. Include the
original account binding as evidence, one-use grant records, incident and
hold evidence, daily reviews and the approved code identifiers. Never export
environment files, broker credentials, service login details or key material.
Never execute code from an archive.

Use [consistent PostgreSQL exports](aegis-backup-database.md). Lock order is
installation, Max writer, Testudo archive, then PAPER account and review
locks. Use nonblocking acquisition. Bound live reads and release the locks
before compression, network transfer or verification. Avoid the opening,
preflight and daily publication windows. A post-opening snapshot can
contain more recent executions than the latest close. Record both dates.
Preserve unknown, disputed and incomplete work and distinguish retention of
such evidence from a successful reconciliation. Do not reconstruct missing
orders from holdings or positions from the strategy.

## Windows transfer and operating policy

Use [unencrypted archives](aegis-backup-envelope.md) and the
[Windows SMB client](aegis-backup-smb.md). The owner prioritizes recovery
after losing the host and any local keys. Anyone with read access to an
archive can see its contents, including account and trading records.
Restrict access to the NAS folder, its snapshots and local staging. Require
SMB transport encryption and retain the negotiated signing checks. Never
store a password in task arguments, scripts or logs. Require a fresh filename
for each upload and verify the returned bytes by digest. Keep an independent
local receipt for each generation and preserve pins outside the NAS when
preparing for host loss. Never overwrite a prior backup. NAS snapshot
protection, retention and capacity belong to the storage owner.

Use the signed-in Windows user's existing network credentials. Run under the
same identity as the private display on this Pacific-time host. Schedule
separate weekday checks after opening and after close. Only the framed archive
may cross to the private Windows staging directory. Qualify an isolated restore from
the returned NAS bytes. A transfer-only success does not prove recoverability.
Surface failure via a nonzero task result and a local status file. Missed
runs during host loss, logoff or network outage need independent monitoring.

Use the [Windows runbook](aegis-backup-windows.md) for the two weekday
slots at 08:20 and 17:10 Pacific. The Windows owner must be signed in.
No task is created by a release, probe or restore. Reserve working space
in both Linux and on the Windows backing volume. Use fresh private folders
on the Linux data volume under `/var/tmp` for larger files. The host's
`/tmp` is a small RAM filesystem. Stage retained recoveries on the same
volume as the destination for an atomic rename. Refuse new live reads
during Max and Testudo reserved periods and limit a capture to two minutes
under lock. Take a nonblocking shared lock on the Testudo writer inode
before reading the vault. Never start a backup while it is publishing.

### Host replacement and transition

Retain a verified receipt independently of the host and NAS. It identifies
the archive, SHA-256 and Max lineage. Restoring an `.aegis` file requires no
archive key or GnuPG installation. The Linux runner creates its private
`.aegis-max-backup` directory if missing, using the directory itself for
mutual exclusion across releases. It never needs to read its contents.

For the one-time transition, use the previous release and existing key
locally to verify and open each pinned `.gpg` generation in private scratch
space. Preserve each snapshot's contents and name stem. Record a new digest
before publishing under the new suffix. Fetch each replacement from the
NAS and require a complete offline drill matching the original receipt,
including its close, opening and lineage. Keep the original receipts. Only
after **both** replacements pass may the operator remove the two explicitly
approved originals. No scheduled command converts or deletes NAS archives.

For detached verification use the approved release, the matching Python
environment and PostgreSQL 16 tools in the same paths, with no broker
configuration needed. Compare is an optional check on the original owner
host during the same trading evening. It brackets the read-only PAPER
observation with matching fingerprints from the running and detached
journals. No network requests run under the snapshot locks. A later
snapshot cannot retrospectively prove the earlier broker state.

### Retaining a detached recovery

On a separately provisioned recovery computer, stage the selected archive
in the owner's private Windows stage. Use the original archive name, trusted
SHA-256 and independently retained Max lineage from the same verified receipt.
The optional Linux `extract` operation runs a complete offline drill, verifies
that lineage, and retains the evidence and replay under a new, owner-private
`/home/stocker-testudo/recovered-max-<digest>` directory. Supply the original
environment and interpreter from the [Windows runbook](aegis-backup-windows.md)
and the following arguments after `run.py`.

```text
extract /mnt/c/Users/<profile>/AppData/Local/AegisMaxBackup/stage/<generation>.aegis <sha256> <lineage>
```

The root has a mandatory HOLD. The payload contains the data-only dumps,
manifest, accepted chain and reconstructed replay. A completed verification
record is written last. An interrupted tree without that record remains
unqualified. Never use an existing destination, start services from a
recovery tree or directly execute SQL in a dump. The temporary database
is stopped and removed. If shutdown fails, preserve the private scratch
directory for investigation. Only a separately reviewed procedure may
move the result to a new active installation.

## Restore and reconciliation

Require an independently supplied archive digest and a trusted local release.
Use a fresh owner-private tree with a permanent recovery hold and disposable
PostgreSQL databases listening only on private Unix sockets. Rebuild from the
frozen boundary through the accepted day, with exact native observation,
context, decision, ballot, lineage and final checkpoint agreement. No fresh
market download. Preserve and flag newer evidence separately. Reconcile
every recorded approval with its original mandate series, predecessor and
receipts. Recheck every opening's starting cash, assets and quantities
against the prior verified receipts, including fractional shares, approved
cash changes and delivery adjustments. Reject gaps, unknown orders, disputes, unfinished verification and
missing or reused order identities. Validate the original command journal
and takeover barriers even for a zero-order session.

For the reviewed December 29 formation, require both consumed grants when
the completion markers are present. Match the ten and eight marked receipts
to the original permit digests, session, start times and the second grant's
digest of the first record. Retain incomplete evidence for inspection while
withholding successful verification. The first invested morning may have
only a single post-boundary close and no predecessor checkpoint.

For an explicit current-account comparison only, use the installed read-only
PAPER observer against the restored journal. Require the same account,
original approval, accepted session, cash, positions, verified fills and no
outstanding orders. Compare only at a matching point in time. A later opening
or unexplained movement blocks the comparison. Keep the active trading host
authoritative. Never start an opening, modify a claim, release an incident,
install a restored mandate or modify a running database during a drill.

In a real outage, fence the old machine first. Provision a clean isolated
runtime, obtain the approved software and independent pins, and run the drill
before considering any activation. Review broker activity since the backup,
including any submission whose result was lost. An operator must resolve
every discrepancy using the original identifiers. Any migration to a new
trading host requires its own reviewed procedure and owner authorization.
