# RC1 local continuity and recovery

This is the local RC1 implementation of the [restart design](https://github.com/flabber1835/stocker/pull/858). It covers the private simulation and its separate dedicated PAPER journal on Linux under WSL. All timers remain opt-in. Keep the existing Dell deployment, its schedules and credentials separate. A backup has no trading authority.

## Daily operation

1. Observe the dated directory at 12:30 New York time. The existing simulated evening runs from 16:16. A separate collection job starts at 16:17, independently of the trading decision, yesterday's completion, the evening result and the distribution review. Keep the original dated catalog and freeze current prices, benchmark, BIL and corporate actions. The jobs can reuse the same immutable batches. They retry transient failures within the local window. A failed connection, lost market access, absent inventory or sleeping computer can still leave a gap.
2. Assess the last consistent publication on startup. The same offline replay command works on an original or restored state. Use only stored consecutive evidence plus a separately supplied review for each session. Never guess a listing, invent an event review, submit historical orders or treat a matching balance as execution proof. A blocked model must not block later collection.
3. Attempt a local snapshot at 17:05 New York time on exchange days even if the new close could not publish. Run with local sockets only. Failures raise the existing local alert and have no authority over execution. Never report an older book as current. Report the backup date, last published session, availability of the due collection and manifest SHA-256 separately. Missing evidence must continue to alert even when the older state can be saved. Retries are idempotent for an identical snapshot.
4. A trusted operator can also request a local snapshot or an isolated drill. This release never installs a task, contacts a storage server or enables trading. Sleep, wake and automatic scheduling require qualification on the intended machine.

### Identical same-day retries

Before staging another full copy, compare the source file hashes, release,
due date, account, publication and verified closing session to a retained
generation. A retained unresolved review may exist only in the backup.
Stream the same ordered binary table data as a regular export under the
same locks, including the dedicated PAPER journal. Require exact snapshot
equality including sequences, row counts, digests and identity. Check the
source inventory and publication again. Reuse only after verifying the
complete sealed generation and the normal retention checks.

A change goes through the normal export and restore drill. An unreadable
or conflicting generation blocks rotation. This optimization saves staging
writes on unchanged retries. It still reads source data and retained files.

Before checking for reuse, require the ordinary free-space and inode
reserves on the source and backup volumes, including any pinned Windows
volume. Only a new export needs the additional space estimated for a
staged copy and restore drill. Check both estimates before starting that
export. A successful reuse leaves the independent capacity warning active.

## Retention

Keep the latest seven distinct exchange dates with verified local backups for the same simulated identity. Each successful generation must pass a fresh isolated restore before publication. A repeat of identical input reuses the verified generation. A changed same-day retry can supersede a previous copy only after successful publication and without regressing the verified close. Never prune on failed creation or a regressed clock. Before pruning check all recognized generations and their hashes again. Refuse rotation if any previously backed-up source file is missing or has changed, except for the review correction below. Skip unknown directories, preserve damaged or foreign generations and alert the operator if the set cannot be verified. Never follow links or delete from the source installation. An interrupted cleanup may temporarily leave extra files.

An explicitly unresolved distribution review can be corrected before its
opening is prepared. Preserve its original bytes in each later backup as
`captures/reviews/YYYY-MM-DD.<sha256>.unresolved.json`. Restore that history
alongside the active dated file. Replay reads only `YYYY-MM-DD.json`. Require
the original session, hash, unresolved status and active file, and keep
the ordinary private file and link checks. Copy prior versions into private
staging, never into the running source. If replay has since prepared the
opening, the correction must match the original directory-bound journal
pin. Never replace a resolved review or change a pin. A missing correction,
mismatched pin or damaged older version blocks promotion and rotation.

Before publishing a replacement, compare the immutable journal rows of each
retained generation with the new export. The old rows must remain unchanged
in stable key order. Preserve each intent and claim, including any final
outcome or posted credit identity. Only an unresolved intent can acquire
a final result and only an unpaid claim can acquire a credit identity.
New fills and listing records can sort between older rows. Cash,
positions and the rolling panel may change
through the normal simulation. Verify the journal and closing valuation
independently during recovery. A conflict prevents promotion and rotation.

The scheduled and manual backup paths include the dedicated PAPER journal.
An empty journal can acquire its first RC1 binding. Once bound, every later
generation must retain that account and all previous plans, approvals,
nonces, claim owners, no-trade receipts and disputes. Apply the same
dispute review and sequence rules as in planning. Check all retained
generations even when replacing an earlier snapshot of the same day.
Never replace a populated history with an empty database.

Keep order terms and original pre-trade cash unchanged. An UNKNOWN order
may acquire broker evidence or resolve under its original client ID.
Preserve any observed broker ID and recorded fill time. Confirmed fill
quantity cannot fall, and the price for an unchanged quantity must agree.
When quantity increases, total fill value must strictly increase, even
if the reported average price falls. Compare the products without rounding.
Keep every terminal receipt unchanged. A fresh verification can clear
and replace the automatic verification timestamp. Once a statement
review is recorded, preserve the timestamp, review and cash digest
together. These comparisons cannot verify broker state or resume an order.

Validate every opening independently, even for the first backup or a
restored journal. Two legs of one opening cannot share a broker order ID.
An UNKNOWN receipt may have no acknowledgement yet. Once acknowledged,
apply the broker reader's fill rules even while a position check is pending.
Both `filled` and `partially_filled` require positive shares and a positive
price. A rejection cannot have either. A cancellation or expiry may have
a partial fill. Only a completed fill has a completion timestamp, which
must match the opening session even if the position is unconfirmed.
If fills are present, check sale quantities and purchase
dollars against the original order terms, including the funded cap.
Keep the order unresolved even when the fields agree. Reconstruct
the full remaining fixed purchase commitment at each attempted buy as
described in the [dispatch checks](rebuild-dispatch-checks.md).

On the source and during the isolated restore, check the most recent
seven non-seed publications against the rehearsal input digests required
by scheduled restart. A missing pin, changed digest or conflicting daily
receipt blocks qualification. If a receipt has not been written, verify
the dated inventory and original local batches against that pin without
creating the receipt or reporting the missing capture as complete.
The scheduled backup report lists missing dates from this window and
requests attention even if today's receipt is present. A recoverable
generation remains verified. The alert does not change the saved format.
The [repair job](rebuild-collection.md) restores any retained receipt
byte for byte, including a capture that preceded publication.

For the latest close with an automatic review, also check whether the
dated review needed to continue tomorrow is available. On both the source
and the isolated copy, compare the review with the exact opening evidence
and the receipt pinned in the journal. Use the existing completed-close
relocation rules. Never rewrite an opening pin for a different host.
A conflicting review blocks publication. If the file disappeared before
its first backup, preserve the verified data and report the missing review
date with `status=attention` and `backup_verified=true` on backup, drill
and restore. A completed restore then also reports `restored_stopped=true`.
Recover the original evidence before relying on automatic continuation.
Keep exceptional leader evidence intact and flag that a moved copy needs
operator review. A manual settlement remains subject to its own rules.
Existing retention checks still reject loss of any previously saved file.
File-only verification checks integrity and makes no continuation claim.

A backup can preserve one interrupted opening immediately following the last
publication, through the due date. Check its original directory-bound review,
plan, account and original observations on the source. A shutdown can
precede the daily receipt. In that case check the dated inventory and
original batches against the prepared digest, without writing a receipt.
A present but invalid receipt blocks backup. Retain any saved terminal
observations without clearing the review required for offline replay.
The isolated restore must match those exact files and journal streams
and verify the published prefix without applying the pending opening. Never issue a new review pin
for the scratch path. The saved close stays stale and the attention alert
stays active. Ordinary restart still checks its own path and all intervening
dates. Other conflicts continue to block verification.

### Detecting unfinished backup work

The startup and evening dashboard watch also checks for unfinished local
work. Inspect entries named like generated staging or retirement paths
inside the backup store and scratch drill paths beside the state directory.
Report counts for entries at least 90 minutes old, matching the normal
backup service limit. Repeat after a successful snapshot. An unavailable
check or possible leftovers request attention without invalidating the
verified generation or preventing dashboard publication.

Inspect only entry metadata. Do not follow links, traverse candidates,
expose paths or remove anything. A long manual drill or another state
sharing a parent may account for a warning. Before any manual cleanup
confirm ownership, the job and database status, and which evidence must
be preserved.

### Checking the restored publication

In the isolated restore, compare the manifest's publication digest to the
canonical report produced during the full scheduled restart check. Hold
the rehearsal and offline journal locks and require a read-only transaction.
Use the same verified rolling panel for the report and the BIL mark. Require
the expected account, close, checkpoint chain and every opening, including
the scheduled rehearsal evidence, execution receipts and resulting balances.
One full simulator replay proves those facts for that check only.

Repeat the full check on every new drill. Keep both independent source
reports around the export, the separate checks of restored files and
database streams, the recent publication pins and every older daily
receipt check. Never carry a verification between connections or runs.

## Contents and guarantees

Before replacing or pruning a verified generation, preserve every prior close
(including refusals), rejected capture and dispute with its original incoming
evidence. A pending dispute may acquire a single complete review with a time,
decision and nonblank evidence. Once recorded, those fields are immutable.
The dispute sequence must never move backwards, including across skipped values.
Compare the planning journal even when the publication date is unchanged.

Use a private unencrypted directory under the RC1 state, with mode 0700 directories and 0600 files. Use a separate immutable directory per distinct snapshot. Bind the manifest to the release, simulated identity, exact journal exports, publication, and every retained capture, daily receipt and dated review by size and SHA-256. Exclude system settings, credential files, raw PostgreSQL directories, sockets, logs and dashboard output. Reject links, unexpected content, incomplete exports and changes during capture. Preserve population history, unresolved decisions and original inputs even when a price can be downloaded again.

The two earlier approval layouts qualify only for an empty PAPER database.
Keep their original empty snapshot format. A populated journal requires
the current schema and a verified link to the planning publications under
the [portable state contract](rebuild-portable-state.md). Never add columns
to the source cluster or manufacture a review.

Budget for both databases, files and the isolated restore. Never export
account credentials or automation settings. Keep account identities
private. Preserve the last usable generation across failures. Stop the
backup before exhausting disk space and report low space. Storage on the
same disk provides no protection against loss of the entire disk.

### Capacity on the Dell

Before qualifying an unattended WSL installation, identify the Windows
volume containing the registered Ubuntu virtual disk. As the private
Linux owner create a new `~/.stocker-rc1-windows-volume` file with mode
0600 containing just its lowercase drive letter and a newline. Keep this
machine setting outside the snapshot. For example, on drive C use
`(umask 077 && set -C && printf 'c\n' > ~/.stocker-rc1-windows-volume)`.
Requalify the setting after moving Ubuntu or restoring to a new machine.

Once Ubuntu is running, Windows monitoring calls `Test-RC1Capacity.ps1`
beside `rc1_capacity.py` on a local Windows drive. Require one Ubuntu
WSL2 registration, matching Windows volume, private pin and WSL drive
mount. A mismatch, unavailable check, less than 10 GiB available on
either side or fewer than 10,000 free Linux inodes raises a warning.
These early thresholds give the operator time to review growth.

At each existing space check for export, staging and restore, require
estimated free space plus one GiB on Linux and, when pinned, on the
Windows drive. Stop this operation if the pin or mounted drive is
invalid. Include an allowance for inode use by the staged files and
drill. These are estimates, not reservations. Linux-only rehearsals
without the pin retain their existing filesystem checks. Neither the
Windows probe nor a refused backup controls execution, collection or
database startup.

#### Capacity trends

The Windows health probe records the first successful capacity reading
of each UTC day on the Dell. Keep at most 30 days in an owner-only
`~/.stocker-rc1-space-c.json` for drive C, outside application state.
Only the date number and available bytes on Linux and Windows are stored.
The normal backup and restore paths never record samples.

Once seven samples span at least a week, compare the median of all
pairwise daily rates of space loss on each volume with the available
space above 10 GiB. Warn if either volume could reach that threshold
within 30 days at that rate. This estimate includes unrelated disk use
and can miss sudden changes. The fixed capacity checks always apply.
If a reading is corrupt, future-dated or a pending write remains after
an interruption, the probe warns. With the probe stopped, preserve
the affected history and its `.pending` sibling separately for review
before restarting measurement. Requalify on migration.

Use a fresh owner-only drill directory alongside the private state.
Keep the parent path at most 62 characters long to leave space for the
unique scratch path within the 78-character provisioning limit. As during
provisioning, the owner’s home may be group-readable but must be owned by
the user and must not allow group or public writes. Leave permissions intact.
Budget for the export, market evidence and temporary database. Recheck space
during export and against actual sizes before the drill. Report
`RC1_LOCAL_LOW_SPACE` on a failed space check, full disk or quota exhaustion.

Stage away from completed snapshots. Verify file integrity and database metadata, then restore into a fresh private directory. Recreate the schema using the pinned release and import data only. Check the restored close and identity in a temporary local-only database, then stop it. Verify the restored evidence and the original snapshot again. Publish by atomic rename after file and directory sync. An interruption leaves at most uncommitted private work. A dot-prefixed staging directory is never a restore source. Record the digest independently before copying the directory. Checksums detect damage, but anyone who can replace both the manifest and the trusted digest can replace the backup.

Restore only to an unused private location on a compatible installation with the exact release. The original host and original evidence stay intact. Rebuild connection settings locally. The private drill restores PAPER approvals as evidence and checks the populated copy's read-only default and revoked writes. Never copy secrets, service configuration or execution authority. Keep the restored database stopped until supervised assessment. A different system identity needs fresh host validation and newly staged units. Resolve missing days, any real account changes and sole control before separate authorization could be considered.

## Operating the private simulation

The [independent collection](rebuild-collection.md), [local restart](rebuild-local-replay.md) and [portable database](rebuild-portable-state.md) contracts define the detailed checks. Replay applies only to the packaged RC1 simulation. Runtime files belong under the private Linux account, outside a synced directory or repository. Use the same verified release for creation and restore. Bring the release and its runtime separately when transferring hosts.

The existing host staging procedure renders four additional pairs of user units. They remain disabled until the operator qualifies and installs the release, clock, wake window, private storage and alerts. The capture service uses the existing read-only market binding. Keep PAPER service units disabled. The replay and backup services use only Unix sockets, have no market binding and start independently of the success of the evening simulation.

| User timer | New York time | Purpose |
| --- | --- | --- |
| `stocker-rc1-capture.timer` | 16:17 | Record the day independently, retry within the usual evening window |
| `stocker-rc1-replay.timer` | 17:01 and two minutes after manager startup | Advance the offline model in order through the latest exchange close whose SIP delay has expired |
| `stocker-rc1-backup.timer` | 17:05 | Save locally, run an isolated restore and rotate verified dates |
| `stocker-rc1-repair.timer` | 17:40 to 23:40 hourly on weekdays, plus 12:15 daily | Retry missing collection, then run offline replay and local backup |

Replay and backup run once per activation under their existing 90-minute
service limits. Allow one in-process retry after 120 seconds only for
local lock contention reported within the first two minutes, with the
same due session and a forward-moving clock. A verified backup with
missing evidence, a stale close, or another failed check alerts immediately.
Disable automatic service restarts so a long failure cannot outlive the
retry budget. Later timer activations are independent. Manual commands
make a single attempt.

For an exchange session within a valid local PAPER automation policy,
defer a scheduled backup from 90 minutes before open until 16 minutes
after open, normally 08:00 through just before 09:46 New York time.
This covers the full backup service limit and the opening window plus
one minute. Check each attempt, including a contention retry. Use the
existing local policy check against the verified host settings without
accessing broker bindings. A missing, expired or invalid policy leaves
the normal backup schedule in place. Manual backups and replay are
unchanged. A deferred run reports `RC1_OPENING_RESERVED` and the due
session without claiming verification. It remains eligible for the next
scheduled backup check. Only a verified backup can satisfy that check.

Keep the ordinary close, replay and backup deadlines unchanged. The extra
timer is opt-in. It makes one bounded recovery pass per wake and never holds
the ordinary retry loop open. It checks the published close and the
[scheduled receipt window](rebuild-collection.md#recovery-of-missed-collections)
before skipping work. Between full sweeps, a valid receipt header can skip
a timer wake without proving the current integrity of its market batches.
It skips a delayed wake during the ordinary jobs from
12:30 until 17:40. On startup a persistent timer may fire for missed work.
The 12:15 pass can recover an earlier date even on weekends if the host is
awake. It never acquires tomorrow's listings for a past date.

The repair job starts only the isolated simulator services. The provider
process exits before separate local-only replay and backup jobs run. Launch
both even on partial failure so later evidence can be protected behind an
older gap. Backup follows replay without requiring replay success.
Successful replay refreshes the dashboard. A partial recovery, missing
review or conflicting input leaves a local warning. A later success never
clears the attention marker. Check the actual last published session and
the backup status. Only a validated idle result can skip work. Reserve exit 42 for this
result and translate it to a skipped service. Any other nonzero result,
including an interpreter or import failure, must flag an error. A healthy
close skips the extra work. Investigate a
failed backup independently even if the book is current.

### Daily backup follow-up

An optional weekday timer at 19:25 and 09:50 New York time checks the
latest due backup separately from collection. The evening check allows
time for the regular job. The morning check follows the protected opening.
These checks never launch collection, replay or execution. They request
the same backup service if a successful completion is missing. A request
while that service is running coalesces with the running job.

The scheduled backup invalidates its previous success marker before work.
The sole retrospective formation can be the due close, for example
when a Saturday installation starts from Friday's history. There is no
dated daily observation to restore for that seed. When the daily file is
absent, record the verified formation digest in the manifest and repeat
the identity check in the isolated drill. Report `formation_seed=true`
and `captured=false`. Only that explicit, current generation can satisfy
the completion check without a daily receipt. A later ordinary close,
an older publication or an ordinary initial collection never qualifies.
Leave earlier manifest encodings unchanged and never manufacture a file.

After a fully current verified result it atomically records the digest in
the private state directory. A follow-up can skip only for that date's
published generation and matching release, account, digest and receipt.
This marker is a scheduling hint. Never use it as a trusted restore digest,
as proof of present integrity or as trading authority. Keep old failure
alerts visible. A missing, interrupted or deferred attempt is eligible for
another check. Neither check changes the ordinary 17:05 backup.
An unwritable marker raises a separate warning and must never block a
backup or discard its verified result.
Record a current, verified backup before reporting any independent scratch
warning. Keep that warning visible for inspection. A leftover directory
alone does not require another backup.

The regular timers use persistent weekday wakes. On a late wake the backup and replay choose the latest completed eligible session, even on a holiday. Never label a missed observation as captured. The same-day collector skips non-sessions. Existing local alerts apply. The database must be running for commands against the current state. To check the installation, set `release`, `revision`, `state` and `pin` from the staged unit for that state. The pin binds the local database and shadow settings. Run these commands as the private Linux owner.

```sh
py="$release/.venv/bin/python"
tool="$release/rebuild/deploy/recovery.py"
"$py" -IB "$tool" assess "$revision" "$state" "$pin"
"$py" -IB "$tool" replay "$revision" "$state" "$pin"
"$py" -IB "$tool" backup "$revision" "$state" "$pin"
```

Run assessment first. It reads only. Pending days still require the full model checks. Replay changes the simulation only. An unavailable day, unresolved review, conflicting receipt, unverified leader change or unfinished publication stops the model. Keep collecting later dates. Recheck after a qualified review or recovery of original files. A previous review bound to an unfinished opening on a different absolute path requires operator intervention. Do not rewrite a digest to bypass it.

The backup prints its due date, last published session, capture status and manifest digest. A nonzero outcome with `backup_verified=true` means there is a usable saved state but a missing capture, missing review or stale publication needs attention. All other failures require checking private storage, the current journal and the original evidence. Allow at least one GiB of free space beyond estimated staging and drill needs. Retain the digest separately. Check for uncommitted work after an interrupted job. Never use a hidden temporary directory for restore.

### Supervised review after an interrupted backup

Keep detection independent of cleanup. Never schedule cleanup. For
optional registration on a qualified Linux filesystem with user
extended attributes, the private owner can create a fresh 0600 file
before future backups using
`(umask 077 && set -C && printf 'review-v1\n' > "$state/scratch-review")`.
Keep it outside snapshots. Tag new stages and local drills with their
purpose, identity and originating installation. Clear the stage tag
before sealing. Never infer ownership from an old directory name.

Pause backup work, confirm no recovery, drill or database job is using
the candidate and preserve the latest verified backup. Identify exactly
one old stage in the private backup store by basename. With the same
variables as above, run a preview and review its byte and file counts.
Only proceed when the incomplete export is confirmed disposable.

```sh
"$py" -IB "$tool" review-stage "$revision" "$state" "$pin" "$basename"
# After review, supply the exact preview digest from the first command.
"$py" -IB "$tool" review-stage "$revision" "$state" "$pin" "$basename" --remove-confirmed "$digest"
```

Require an exclusive backup lock, a matching local registration, at
least 24 hours of inactivity, a private directory and only named
PostgreSQL binary export files. Recheck the reviewed identities, sizes
and modification times. Remove only those individual files and empty
directories. Refuse a changed preview, unknown names, links, mounts,
captures, manifests and completed or retired generations.

Always leave interrupted drills for manual recovery. Inspect the tag
with `getfattr -n user.stocker_rc1_work` where available. Identify
the original owner, installation and run from the private journal.
Check the exact scratch database with the matching release's
`pg_ctl -D "$work/d/data" status`. Confirm no process is using the
tree. A stale PID file, a live process, a missing identity or any doubt
requires investigation. Preserve uncertain material separately before
any manual intervention. Never stop an unrelated database or remove a
PID file to force cleanup. After review, verify the last known good
backup and recheck disk capacity before the next scheduled job.

### Verification and relocation

For verification and relocation take `day` and `digest` from that record. Use a short, private, absolute parent directory (up to 62 characters for drills) outside the source and release for the local drill and a new destination for the restore. The commands do not replace a running installation.

```sh
source="$state/backups/$day-$digest"
"$py" -IB "$tool" verify "$revision" "$source" "$digest"
"$py" -IB "$tool" drill "$revision" "$source" "$digest" "$private_parent"
"$py" -IB "$tool" restore "$revision" "$source" "$digest" "$private_parent/new-state"
```

Verify checks the stored files without starting a database. Drill provisions a disposable database and removes its own scratch state after shutdown. Restore leaves the new database stopped with fresh local settings and without market credentials. After a supervised decision to use the restored state, stage fresh units and obtain its new pin. Start only its isolated database before assessment. The original and the restored state then use the same replay command. A successful drill does not establish account authority or protect against physical disk loss. There is no remote transfer.
