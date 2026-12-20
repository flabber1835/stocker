# Daily market evidence during a trading interruption

Repair, replay and local backup share one cutoff for choosing the latest
completed session. Convert an aware clock to New York time and use the
exchange calendar's actual close plus the market data delay. The cutoff
is inclusive. Before it, use the preceding exchange session. The dashboard
keeps its own grace period for publication and does not determine which
session is eligible for recovery.

RC1 needs to remember each observed market day even when a simulated opening,
a review or the previous day's calculation is unresolved. A separate optional
capture job runs on the [evening schedule](rebuild-trading-day.md#scheduled-rc1-retries-and-alerts)
without invoking the simulator or an order command. It can run with the normal
evening job. Each job must retry a busy inventory writer within the existing
five-minute retry limits. Missing reviews cannot stop this capture.

1. Use the offline planning database and existing read-only provider bindings.
   Require the dated Alpaca directory and completed OpenFIGI decisions under
   the current classification policy, including exclusions and unresolved
   results. Reuse a completed directory. A fresh directory still requires
   the Alpaca account identity check and same-day observations in New York.
2. After close and the SIP delay, capture the usual raw and split price
   batches for the eligible tickers and BIL, the two SPY closes and the
   complete corporate-action window. Preserve actual price gaps. Use the
   existing immutable, scoped files and writer locks. Retry only missing
   batches. A prepared rehearsal already pins its inputs and requires those
   original files. Before resuming a simulated opening, both ordinary
   retries and offline recovery compare every prepared and simulator
   quote, including BIL, to the raw opening price in the original files.
   This check also applies before the daily receipt exists. Ordinary retries
   retain the original leader confirmations. Offline recovery still requires
   review of unpublished terminal marks or exchange confirmations.
3. Verify the stored files and bind them to the full catalog. Atomically
   publish a private, unencrypted `captures/daily/YYYY-MM-DD.json` receipt
   only after successful verification. Include the version, session,
   UTC completion time, a SHA-256 of the policy and all listing identities,
   decisions and observation intervals, and the existing input digest.
   Sample the clock after rereading and verifying the stored files. If the
   New York date has changed, leave the receipt unpublished. The timestamp
   cannot attest to the acquisition time of every earlier batch.
4. Repeat attempts with a receipt must verify the original inputs and
   catalog offline. Never replace a conflicted receipt. Local verification
   requires no directory creation, lock files or provider access. A missing
   or mismatched input requires investigation. Report a safe fixed reason
   and a failing exit after permanent failures or exhausted attempts.

A receipt proves the selected inputs were captured. It says nothing about
market days for which there is no receipt, the completeness of a later
review, an opening outcome or the authority to trade. A network failure,
invalid binding or an outage during collection can still leave a gap.
Keep collecting subsequent dates. Replay requires the original ordered
checks and an independent review wherever the ordinary day requires one.

## Recovery of missed collections

Run the pinned `shadow_host.py repair` command with the same revision, state
directory and settings pin as capture. This is an RC1 simulation command.
It can read market providers and write capture evidence. It cannot open
the book, submit orders, create a review or grant trading authority.

Give today's completed session priority, including a late same-day inventory
refresh when required. Check outstanding earlier exchange sessions after
the last published close in order, including on weekends. Also check the
latest seven non-seed publications, covering one local retention window.
A newer close cannot clear a missing receipt within that window. Scheduled
assessment, replay and the late timer check the same window. A standalone
manual rehearsal without daily collection or dated reviews keeps its
original contract. Older history remains subject to backup verification.

The 17:40 and 23:40 New York checks and the 12:15 catch-up check retain
the full comparison of dated catalogs and market batches. Limit the cheaper
check to the five intervening weekday timer windows, 18:40 through 22:40
New York, within five minutes of each scheduled time. Wakes outside those
windows, including delayed starts, use full checks. Each intervening wake
still checks for missing receipts, validates their dates, canonical bytes
and applicable journal pins, and raises an alert on conflicts. Behind a
gap, repair still fully checks the current session and the next unpublished
session and verifies every recovered input. A changed older market batch
can escape an idle check until the next full comparison. An idle result
cannot advance a projection or authorize an opening. Assessment, replay,
review, backup and restore retain their full evidence checks.

For each published day require its rehearsal on the same account, linked
to the preceding plan and digest. Match the receipt and original files
to the staged input digest. Only repair may complete a missing published
receipt in this recovery path. It uses the original inventory and local
files only. Missing proof, changed data or a conflicting receipt requires
attention. Never overwrite an existing receipt or repeat a simulated
opening to restore one. Limit a pass to five older collections requiring
work and report the first unresolved date.
A later run can continue. Missing historical listings never prevent today's
collection. Never request today's asset list or a new OpenFIGI decision as
a substitute for a missing past observation.

When more than five older receipts are missing, continue after the last
older attempt on the next pass and wrap around in date order. Record that
date just before attempting recovery so an interrupted request also yields
its place. A private ten-byte `.repair-cursor` in the capture directory
only affects scheduling. It is omitted from backups. Without a usable
date start at the oldest gap. Always try today's collection first, check
existing receipts and report the earliest unresolved date, including an
attempt deferred by the limit. Replay still requires consecutive evidence.

A past day needs its own original, complete dated inventory. Recover from
the saved market batches first. Only when the opening has never been staged
may missing batches be requested from Alpaca for the original interval.
An interrupted opening requires the exact original files and digest.
A damaged receipt, inconsistent inventory or unverifiable adjustment holds
the session. For a retrospective collection reject a changed split basis
between raw and split-adjusted prices. Preserve real gaps as in daily
collection and keep all original opening, leader, event and publication
checks. Never reprice a published decision.

Before completing any missing receipt, including today's capture awaiting
review or an interrupted opening, check retained local
[backups](rebuild-local-backups.md) once under the nonblocking backup lock.
Validate each retained manifest, its digest, identity and chronology.
For this lookup verify only the requested receipt paths, private directories,
sizes and hashes. Never borrow a receipt from a missing, changed or unlisted
file. Damage to an unrelated export or batch must not block today's collection.
Keep full generation verification mandatory during backup, rotation and restore.
All copies of that receipt must agree. Recheck those exact bytes against
the current dated inventory, original market files and any prepared or
published rehearsal digest. A retained receipt can predate preparation.
Do not refresh a directory or download market data to restore it. If
there is no backup store or no retained copy, the ordinary same-day
collection still runs first. A busy or unverifiable store requires retry.
Restore only the missing receipt using no-replace publication. Preserve
its original completion time. An invalid manifest or conflicting receipt
blocks recovery. This check cannot restore other files, rotate a backup
or change the journal.

Apply the same check to the ordinary same-day capture job before
refreshing inventory, even when no review or opening has used the receipt
yet. A manual or early backup may already contain its original completion
time. Use the configured shadow account and current publication history
to check the backup and any opening pin. A retry with a live receipt
continues to verify it locally without scanning backups. Recheck the
configured account and original publication or preparation link under
the rehearsal lock. Require the exact automatic review seal where one
exists and reject timestamps later than the current observation. Apply
the same rule to a competing publication. If the live file disappears
before verification, stop that attempt without issuing a new receipt.
Reuse a negative backup lookup across scheduled retries only while the set of
generations is unchanged. Keep the repair job's single lookup for all missing
dates in a pass. Check the journal for a broken publication or preparation
link on every missing-receipt attempt, even without a backup directory.
If a prepared or published opening pins the inputs and no retained copy
exists, complete the receipt under the rehearsal lock using that digest,
the original dated inventory and the saved market files. A missing
classification must stop capture even if a replacement would leave the
same tickers eligible.
The automatic evening job can run before capture. If a receipt is
missing and an opening already pins the inputs, check the original
inventory locally before continuing the review. Leave any receipt
creation or restoration to capture and repair. A busy rehearsal lock
during this check uses the evening job's bounded retry schedule.
Ordinary capture may precede the first publication when there are no
rehearsals or retained generations. An empty backup directory is harmless.
A busy rehearsal or backup lock follows the capture job's bounded
five-minute retries. An invalid manifest or requested receipt stops the attempt immediately.

Keep the original same-day receipt format and time checks. When no backup
contains the receipt, record a later completion as
`rc1-daily-recovered-1`, explicitly dated after the session
in New York. Revalidate its timestamp, inventory and market digests offline.
This records the version available at recovery. Provider corrections mean
it cannot establish exactly what a missed original download would have
returned. It is usable for the private simulation only. Any missing
independent review or conflict still holds replay at the first affected
session. A missing dated inventory needs investigation and may be
irrecoverable. Never shift today's observation back to make a gap disappear.

## Interruption during publication

On Linux, write and sync an unnamed file in the destination directory.
Publish it once with a no-replace link through the open file descriptor,
then sync the directory. A process exit before the link leaves no name.
An exit after it leaves exactly one complete file. A retry must never
overwrite a competing observation. Require filesystem support for unnamed
temporary files and access to the process's own file descriptors in procfs.
Report an error if either is unavailable. Never ignore unexpected directory
entries or remove an earlier file automatically during a retry.
