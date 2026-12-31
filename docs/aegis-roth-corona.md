# Release 5.8 — the held Roth dashboard

Replace only the private display under the [held support contract](aegis-roth-support.md).
Keep the existing AegisSvc identity, listener, host, user restriction, protected task,
startup and retry triggers, engine checks, no-store responses, CSP and exact
health probe. No shared credentials, new account reads, external analytics,
notifications, broker adapter or trading authority. No changes to any other
task or its execution path. Preserve the status details, close dates and the
distinction between an initial replay and an independent capture. Do not
show an exposure percentage on this dashboard.

## Read boundary

Use the verified 5.5 status as the sole source of host evidence, with its
existing held, unbound, trading-disabled invariants and 150 second ceiling.
The three-pixel line means enabled (green), suspended (red) or stale (gray).
This release cannot report enabled from the held service. Unavailable, overdue,
backgrounded or expired evidence cannot leave a healthy indicator or model
on screen. Retain an accessible text equivalent. No blocking panic dialog.
Use a bounded UTC schedule derived from the pinned XNYS session calendar,
checked in CI, including holidays, early closes and DST. Use host time and
elapsed time. Count to the regular open outside a session and to the closing
bell within it. Suppress the timer outside calendar coverage. The market
data collection deadline is independent of either bell.

Reuse the original canvas, helper history, ticker interaction, numeric
cooldowns and Caesar's Palace logo. A fresh model projection is optional.
It is never an account position report. Identify the Core grid as model
holdings. No invented scores, days, positions or dollar changes. Use neutral
decorative light and an explicit unavailable state when model evidence is
missing or inconsistent. Drop stale data immediately. Never show a partial
or mismatched model. Retain a basic status view on projection failure.

Use a disposable, offline, unprivileged 5.4 guest replay of the exact
published Shared generation in a separate local projection process.
Run only when needed, independently of HTTP requests and existing workers.
Check a fresh matching held observation and verified NAS publication before
and after the replay. Keep off the writer lock. Restrict the output to fixed
model fields (latest 16 sessions of 60 helper scores, holdings, cooldowns)
and private metadata including verified close, generation, boot and target.
Publish by atomic replacement in the private service directory. The
restricted Node HTTP process reads only the reviewed assets, public
configuration subset, status and the narrow model evidence, with generation
checks. No process creation from the web server. Never return credentials,
identifiers, archive digests, file names or raw account information.

## Reel experience

Center the larger logo with Click to enter. Only an explicitly verified
actual Roth session profit or loss may drive the five reels. There is no
such feed or reusable balance in the 5.6 one-time observation. The production
source always returns unavailable. No demo values, fallback to strategy
performance, inference from buying power, or inference of zero. The UI
can exercise the reveal with test inputs only. A future feed needs separate
review for identity, timestamps, session boundaries and cash-flow adjustment.
Use four whole USD digits and a sign. Reject overflows without truncation.
Handle zero as neutral. Spin all five, stop from right to left, disclose
sign and final color last. A mechanical spin and five separate clicks precede
three dings for a gain or a buzzer for a loss. For fewer than four digits,
append fresh random digits to the true magnitude for the animation only.
Settle the four faces right to left. The original release right-aligned
the shrinking amount. [Release 5.9](aegis-roth-readiness.md) supersedes
that motion and the unavailable-only source. Keep the sign spinning
and mark the amount as counting until the true magnitude is visible, then
settle the sign. Never announce, publish, persist, or color an intermediate
number as a result. No extra faces under reduced motion. Sound requires user interaction.
Support reduced motion and silent playback. Cancel playback on expiry or hide.

## Deployment

Use the existing Display task, no new registration. Install reviewed
read-only files in an administrator-owned corona subdirectory of the
5.5 program folder. Update just the two pinned dispatch points in
worker.ps1 and display.mjs. The first selects the new display when installed,
the second allows the existing authenticated HTTP handler to render it.
Preserve the original behavior for installations without the new package.
Keep the old entry points byte-pinned for rollback. Stage and verify exact
new bytes and permissions before cutting over. Disable and drain only the
verified Display task, bind its existing listener to exact user, session,
process, command and start time before any stop. Never terminate by port
or process name alone. Recheck contents and identity and restart the same
task. Verify the private page, health and unchanged other jobs.
On failure use the matched backups to restore the original display only.
Refuse mixed or unexpected identities, files or revisions. No overlapping
servers and no change to Market, Observe, Backup, Drill, 5.4, 5.6 or 5.7.
Allow the existing minute observer to recover from a probe during the brief
restart only after the expected listener, page and health response are verified.
Check model readiness separately after releasing the projection lock.
For later support verification or 5.6 rehearsals, use the reviewed 5.8
dispatch files with the existing 5.5 build identity. The original installer
bundle checks its own file hashes and is only valid after rollback.

## Interrupted dashboard switch

Before disabling Display, persist an administrator-owned transition record
under the support program root. Pin the task identity, initial enabled
state, old and new releases, engine and direction. Record progress through
drain, replacement and activation. Verify the complete selected payload,
listener and health before retiring this record. Refuse another switch
while a transition remains unresolved.

Use Recover with the same reviewed package after interruption. Reconcile
actual file bytes and task state against the record, including an absent
active directory between the two version moves. Preserve both packages.
Restore the pre-switch version or confirm a healthy completed activation.
Only a known Display task may be restarted. Reject mixed, unknown or
overlapping listeners and unexpected payloads. Do not stop or change any
other job. Recovery is repeatable across a further interruption.
