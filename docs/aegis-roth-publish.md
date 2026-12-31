# Held Roth publication after readback

These changes apply to the existing 5.5 Market, Backup and manual Drill worker.
They preserve the service identity, schedule, encrypted SMB transport, Shared
format, installed display dispatch and trading hold. Display and Observe remain
independent of the writer lock. Upgrade the reviewed 5.5 worker and Node runtime
together before checking the previous 5.8 assets or switching to the next UI.
Retain the existing support build identity used by the task definitions.
The next UI receives read permission for exactly two additional private files,
`session.json` and `monitor.json`. The previous 5.8 listener keeps its original
read list. Neither listener can access enrollment, staging or credential files.

### Updating an existing support installation

Run the reviewed upgrade helper from a protected, verified release. Require the
ten prior 5.5 support files under `prior-support/`, including the installed
5.8 dispatch, and the separate original `prior-support/roth_worker.ps1`.
Stage the corresponding ten support files and one new 5.4 worker. Verify their manifest,
installation, service SID, engine proof, original build, held current status,
and original task definitions before maintenance. Keep Display running, Drill
disabled and the credentials, settings and schedule definitions untouched.
Disable only Market, Backup and Observe, drain their workers without killing
them, then acquire the private writer lock. Require enough space between writer
slots to perform this work. Pin the legacy receipt under the lock.

Use an admin-owned transition record and atomic file replacement. While a
transition is incomplete accept only the pinned pair of old/new bytes for
each leaf. Resume under the same reviewed package and existing registration.
Verify the complete new set before enabling Observe and the writers. Require
a new successful observation and fresh held status before recording completion.
On interruption run the same package's Recover action. An unknown file, task
or changed identity requires inspection. This step never runs a manual close,
drill or order. The next writer performs the first NAS checkpoint enrollment.

The only 5.4 change is replacement of the pinned Windows worker at its
existing location under the same ACL. Leave the active Engine and its anchor
running. Recheck the proof, engine run and process identity throughout the
operation. New support processes import its registration and bounded WSL
status helpers immediately. Engine startup uses the new deadline checks on
its next launch. No modification to the guest disk, seed, registration,
original proof, running Engine or other 5.4 helpers is permitted. A host
restart before recovery requires a fresh verification of the running Engine.

## Time and failures

Keep one monotonic work budget from task entry. Allow at most 48 minutes,
shortening Market to finish before the next writer slot, including the
33-minute retry gaps and evening backup. A scheduled backup must finish inside
25 minutes of its slot. Reserve time for the outer task and pass the remaining
milliseconds to Market, Inspect, Restore and Backup. Check time before and
after transfers and before committing success. An in-flight blocking SMB call
can still outlast its budget. Keep Task Scheduler's hard stop and refuse to
acknowledge late work. A short wait for a busy writer consumes the same budget.

Capture and durable selection take priority. Resume the oldest unpublished
selection in order on the next writer when a run runs short or fails, including
a failed new capture. Commit successful readbacks even if a later close is
overdue. Report overdue status after that durable progress and suppress the
scheduled success signal. A scheduled success requires a fresh readback of
the current close within its window.

## Enrollment and recovery evidence

Keep using the pinned existing NAS destination and its `RothShared` directory.
Only first commissioning by manual Drill can initialize a new destination.
For the existing deployment, drain the writer and pin the exact legacy private
`published.json` SHA-256 in admin-owned support `publication.json` as
`{"version":1,"receipt":"<lowercase hex>"}`. Require a matching held receipt,
its sealed local selection and verified existing remote inventory before
creating the first legacy checkpoint. Preserve its original replay time.
Never silently seed a missing destination from the local copy. Existing
upgraded hosts also require the previous remote checkpoint and its Shared
evidence. Treat missing or conflicting evidence as a recovery incident.

Keep one append-only `RothCheckpoints/<shared_sha256>.json` record per
generation outside Shared. Include seed, close, lineage, Shared digest,
verification metadata digest, predecessor, prior checkpoint hash and UTC
readback replay time. The legacy checkpoint is the trust boundary for
pre-upgrade history. Stage the exact record privately after independent restore
and engine verification. Publish it without replacement and read its bytes
back before advancing the private pointer. Repeat slots re-prove the bytes
and restore while keeping the original generation checkpoint. On interruption,
retry against the same local record and accept only identical remote bytes.
A local record alone cannot acknowledge a run.

Keep the newest small checkpoint and its digest independently of both the Dell
and NAS. For host loss compare that copy to the NAS head, follow the recorded
predecessor hashes, check the pinned Shared manifest and verification metadata,
then require a fresh isolated held restore from the reviewed recovery kit.
An older valid prefix alone cannot prove freshness. Copying the independent
record elsewhere and a clean replacement-host rehearsal are separate operations.
Never delete prior Shared files, checkpoints, unknown folders or remote partials.

## Local scratch

Under the exclusive writer lock record the exact new random private return
directory and sealed selection before receiving objects. Reclaim only that
directory's expected direct files and transport partial on success or failure.
Resume cleanup after interruption before creating another directory. Stop on
unknown entries, invalid evidence, links or ACL drift. Preserve all unrelated
and pre-upgrade scratch. This bounds retained return data to one active run.
