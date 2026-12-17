# RC1 local continuity and recovery

This is the offline RC1 implementation of the [restart design](https://github.com/flabber1835/stocker/pull/858). It is for the private simulation on Linux under WSL. All timers remain opt-in. Keep the existing Dell deployment, its schedules and credentials separate. A backup has no trading authority.

## Daily operation

1. Observe the dated directory at 12:30 New York time. The existing simulated evening runs from 16:16. A separate collection job starts at 16:17, independently of the trading decision, yesterday's completion, the evening result and the distribution review. Keep the original dated catalog and freeze current prices, benchmark, BIL and corporate actions. The jobs can reuse the same immutable batches. They retry transient failures within the local window. A failed connection, lost market access, absent inventory or sleeping computer can still leave a gap.
2. Assess the last consistent publication on startup. The same offline replay command works on an original or restored state. Use only stored consecutive evidence plus a separately supplied review for each session. Never guess a listing, invent an event review, submit historical orders or treat a matching balance as execution proof. A blocked model must not block later collection.
3. Attempt a local snapshot at 17:05 New York time on exchange days even if the new close could not publish. Run with local sockets only. Failures raise the existing local alert and have no authority over execution. Never report an older book as current. Report the backup date, last published session, availability of the due collection and manifest SHA-256 separately. Missing evidence must continue to alert even when the older state can be saved. Retries are idempotent for an identical snapshot.
4. A trusted operator can also request a local snapshot or an isolated drill. This release never installs a task, contacts a storage server or enables trading. Sleep, wake and automatic scheduling require qualification on the intended machine.

## Retention

Keep the latest seven distinct exchange dates with verified local backups for the same simulated identity. Each successful generation must pass a fresh isolated restore before publication. A repeat of identical input reuses the verified generation. A changed same-day retry can supersede a previous copy only after successful publication and without regressing the verified close. Never prune on failed creation or a regressed clock. Before pruning check all recognized generations and their hashes again. Refuse rotation if any previously backed-up source file is missing or has changed. Skip unknown directories, preserve damaged or foreign generations and alert the operator if the set cannot be verified. Never follow links or delete from the source installation. An interrupted cleanup may temporarily leave extra files.

## Contents and guarantees

Use a private unencrypted directory under the RC1 state, with mode 0700 directories and 0600 files. Use a separate immutable directory per distinct snapshot. Bind the manifest to the release, simulated identity, exact journal exports, publication, and every retained capture, daily receipt and dated review by size and SHA-256. Exclude system settings, credential files, raw PostgreSQL directories, sockets, logs and dashboard output. Reject links, unexpected content, incomplete exports and changes during capture. Preserve population history, unresolved decisions and original inputs even when a price can be downloaded again.

One older RC1 schema is supported for input. The unused approval table may lack both later review columns. Require that exact table shape and a fully empty PAPER journal before exporting an empty stream. Restore the current schema. Never add the columns to the source cluster or manufacture a review.

Only an offline planning journal and an unused PAPER journal qualify. Refuse active or bound PAPER state. Never export account credentials or equate a shadow restore with recovery of a funded account. Preserve the last usable generation across failures. Keep room for another generation and the restore check. Stop the backup before exhausting disk space and report low space. Storage on the same disk provides no protection against loss of the entire disk.

Stage away from completed snapshots. Verify file integrity and database metadata, then restore into a fresh private directory. Recreate the schema using the pinned release and import data only. Check the restored close and identity in a temporary local-only database, then stop it. Verify the restored evidence and the original snapshot again. Publish by atomic rename after file and directory sync. An interruption leaves at most uncommitted private work. A dot-prefixed staging directory is never a restore source. Record the digest independently before copying the directory. Checksums detect damage, but anyone who can replace both the manifest and the trusted digest can replace the backup.

Restore only to an unused private location on a compatible installation with the exact release. The original host and original evidence stay intact. Rebuild connection settings locally. Never copy secrets, service configuration, approvals or authority from a different host. Keep the restored database stopped until supervised assessment. A different system identity needs fresh host validation and newly staged units. Resolve missing days, any real account changes and sole control before separate authorization could be considered.

## Operating the private simulation

The [independent collection](rebuild-collection.md), [local restart](rebuild-local-replay.md) and [portable database](rebuild-portable-state.md) contracts define the detailed checks. This feature is limited to the packaged RC1 simulation. Runtime files belong under the private Linux account, outside a synced directory or repository. Use the same verified release for creation and restore. Bring the release and its runtime separately when transferring hosts.

The existing host staging procedure renders three additional pairs of user units. They remain disabled until the operator qualifies and installs the release, clock, wake window, private storage and alerts. The capture service uses the existing read-only market binding. Keep PAPER service units disabled. The replay and backup services use only Unix sockets, have no market binding and start independently of the success of the evening simulation.

| User timer | New York time | Purpose |
| --- | --- | --- |
| `stocker-rc1-capture.timer` | 16:17 | Record the day independently, retry within the usual evening window |
| `stocker-rc1-replay.timer` | 17:01 and two minutes after manager startup | Advance the offline model in order through the latest exchange close whose SIP delay has expired |
| `stocker-rc1-backup.timer` | 17:05 | Save locally, run an isolated restore and rotate verified dates |

Timers use persistent weekday wakes. On a late wake the backup and replay choose the latest completed eligible session, even on a holiday. Never label a missed observation as captured. The same-day collector skips non-sessions. Existing local alerts apply. The database must be running for commands against the current state. To check the installation, set `release`, `revision`, `state` and `pin` from the staged unit for that state. The pin binds the local database and shadow settings. Run these commands as the private Linux owner.

```sh
py="$release/.venv/bin/python"
tool="$release/rebuild/deploy/recovery.py"
"$py" -IB "$tool" assess "$revision" "$state" "$pin"
"$py" -IB "$tool" replay "$revision" "$state" "$pin"
"$py" -IB "$tool" backup "$revision" "$state" "$pin"
```

Run assessment first. It reads only. Pending days still require the full model checks. Replay changes the simulation only. An unavailable day, unresolved review, conflicting receipt, unverified leader change or unfinished publication stops the model. Keep collecting later dates. Recheck after a qualified review or recovery of original files. A previous review bound to an unfinished opening on a different absolute path requires operator intervention. Do not rewrite a digest to bypass it.

The backup prints its due date, last published session, capture status and manifest digest. A nonzero outcome with `backup_verified=true` means there is a usable saved state but a missing capture or stale publication needs attention. All other failures require checking private storage, the current journal and the original evidence. Allow at least one GiB of free space beyond estimated staging and drill needs. Retain the digest separately. Check for uncommitted work after an interrupted job. Never use a hidden temporary directory for restore.

For verification and relocation take `day` and `digest` from that record. Use a short, private, absolute parent directory outside the source and release for the local drill and a new destination for the restore. The commands do not replace a running installation.

```sh
source="$state/backups/$day-$digest"
"$py" -IB "$tool" verify "$revision" "$source" "$digest"
"$py" -IB "$tool" drill "$revision" "$source" "$digest" "$private_parent"
"$py" -IB "$tool" restore "$revision" "$source" "$digest" "$private_parent/new-state"
```

Verify checks the stored files without starting a database. Drill provisions a disposable database and removes its own scratch state after shutdown. Restore leaves the new database stopped with fresh local settings and without market credentials. After a supervised decision to use the restored state, stage fresh units and obtain its new pin. Start only its isolated database before assessment. The original and the restored state then use the same replay command. A successful drill does not establish account authority or protect against physical disk loss. There is no remote transfer.
