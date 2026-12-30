# Release 3 • Aegis Max external outage monitoring

For [Release 5](aegis-unattended.md), background tasks replace the
signed-in deployment. Scheduled success requires both the full backup
and a verified portable recovery of the same generation.

The [private notifications service](aegis-max-notifications.md) cannot report
loss of its own computer or network. A separate, windowless Windows task
reports to three owner-selected Healthchecks.io checks. It has no trading
authority, broker access, credentials for the private web app, or ability
to start a worker or backup. A monitoring failure never changes an incident,
mandate, strategy, portfolio, or order. Keep PAPER and LIVE separate.

## What each notification means

* The heartbeat reports a responsive private dashboard and current original
  Linux heartbeat through [the approved network interface](aegis-watch-network.md).
  Require a successful reading before each success ping. A deliberate hold
  still needs a working monitor. Existing private push remains responsible
  for holds, missed trading jobs and execution issues. A green external
  heartbeat alone cannot certify trading readiness or handset delivery.
* Independent morning and evening checks use [backup evidence](aegis-watch-backups.md).
  Only send success after reading the completed local operation and both
  matching receipts from the designated Pacific weekday slot. Never backfill
  from an old transfer, manual migration, different slot or late restore.
  Keep polling for a completed operation until the 30-minute deadline.
  A missing or invalid proof at the deadline produces a failure signal,
  including on a first run. A proved on-time backup can still be reported
  after a transient delivery failure within the same slot. No NAS access.

Create a Simple heartbeat check with period five minutes and grace five
minutes. Configure two Cron checks with timezone America/Los_Angeles,
expressions `20 8 * * 1-5` and `10 17 * * 1-5`, each with 30 minutes grace.
Enable independent Pushover and email notifications. Treat ping identifiers
as secrets. Use dedicated checks, exclude sample checks, and never send
account data, local names, reports or logs. A New check has no missed-ping
protection until activated. Test connectivity separately using the
[log-only endpoint](https://healthchecks.io/docs/http_api/) for backups.
Confirm both first scheduled deliveries independently. Until then a
complete host outage is covered by the heartbeat once it is active.

## Installation and operation

Use the reviewed `rebuild/aegis_watch` modules from one Git revision with
the existing Node 24 runtime. Install under the private signed-in owner's
`%LOCALAPPDATA%\AegisMaxWatch\app-<revision>`. Use ACLs restricted to the
owner, SYSTEM and Administrators. Put `settings.json` beside the release
directory with exactly `origin` (the pinned private dashboard origin),
`heartbeat`, `morning`, `evening` (distinct UUIDs), and `installedAt`
(initial commissioning time in Unix milliseconds). Preserve this time
across upgrades. Keep only bounded, non-sensitive operational state under
the sibling `state` directory. Never put private identifiers in a command
line, repository, installer logs, environment or error reports.

Register one limited interactive task with a logon trigger and an
indefinitely repeating one-minute trigger. Ignore overlapping starts and
bound each run to 50 seconds. Use the Windows system console host with
`--headless` and the full quoted Node path, retaining the dashboard's
windowless behavior. Use Node permissions for reads of the immutable
application, settings, local state, backup status and receipts, and writes
only to local monitor state. No child-process permission. Run `watch.mjs`
without arguments. The only manual modes are `--check` (local readiness
and authenticated dashboard read, no external requests or state writes)
and `--probe-backups` (two explicit empty log signals only).

Poll once per minute, suppressing heartbeat sends until roughly five
minutes after the previous acknowledgement. Do not refresh that timestamp
on an error. If the dashboard stops answering or the Linux observation
expires, withhold the heartbeat until recovery. Healthchecks independently
declares an outage ten minutes after its last success. Process backup
evidence independently even during a dashboard outage. Record a slot only
after positive acknowledgement. A lost response may result in a repeated
delivery of that signal. Keep the latest acknowledgement per channel and
replace a small local report atomically. Reject invalid private configuration
or unreadable state. The console host may hide exit codes, so inspect
the private state and external receipts directly.

## Qualification and rollback

Run synthetic tests with no network, verify the restricted launch against
the real private endpoint, and verify the two log probes. After a successful
heartbeat, with approval and outside backup windows, interrupt only this
sender for longer than ten minutes. Confirm an independent Down alert and
subsequent recovery on the owner's devices. Restore the task even if an
alert does not arrive. Verify automatic operation and signed-in scheduling.
Logoff, sleep or loss of the host should cause a missed heartbeat.

To roll back, disable only this task and restore the previous reviewed
action if present. Review outstanding alerts with the owner before pausing
any external checks. Never deactivate or change a trading, display or
backup service to test external monitoring.
