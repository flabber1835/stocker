# Testudo shadow host

Verify the collector application digest in the same pass as its local cluster
inspection. Independently measure the active worker against its private
installation manifest (REVISION and APP_SHA256). Check the worker directory
name against the full revision. These checks detect accidental package drift.
Provision both pins from a separately verified release at installation.

Log only allowlisted failure codes, operation, date, elapsed milliseconds,
peak resident memory and process I/O counts. Repeated failures keep a single
local attention marker. Automatic work can retry normal inputs. Restore,
replacement of historical records and resolution of a missing session are
operator decisions. The scheduled worker must never perform a restore.

Run only the isolated Linux research job as stocker-testudo (UID 1002)
using the existing private Python environment with isolated imports and
bytecode writes disabled. The installed script is under
`/home/stocker-testudo/testudo/research/weekend-<revision>/rebuild/deploy`.
No broker configuration, account journal, submission or network data
source is part of this job. Refuse an enabled installation, an automation
file even if unreadable, an unexpected identity, a release mismatch,
a different planning socket or ambient PostgreSQL configuration.

The host uses `research/shadow-2016` beneath the Testudo base directory.
Pre-create this and the service's `vault` privately. Pin one immutable
`identity.json` with the journal origin, adopted candidate digest and seed
session. Use mode 0700 on private directories, 0600 on private files and
a 077 process mask. All three jobs take the same nonblocking exclusive
`.writer.lock` before reading or advancing the research journal. Keep the
journal and collector in separate databases on the local socket. Only
the close job can write to the research database. Use a read-only collector
connection. Preserve the collector's independent schedule during outages.

The writer lock covers the research jobs alone. The independent collector
can still append a new receipt. Compare the committed receipt with its
stored session and digest on every run, even when there is no new work.
Only the seed itself may use a historical boundary without a daily receipt.
Read each new receipt from the private capture directory. The rolling
journal rechecks the original bytes and catalog before committing a day.
The backup service checks its capture index and receipt digests before
publication. Recheck the due receipt after each job. Concurrent changes
raise a local alert and require a retry. Never stall the collector by
holding its locks through a replay or backup.

Derive the due session from the UTC clock and the exchange calendar.
Allow 45 minutes after each actual close for collection. Earlier in the
day, on weekends and on holidays keep the previous completed session.
A seed-only status is acceptable until the first subsequent close is due.

* `close` advances consecutive sessions one at a time. Stop at the first
  missing receipt or unverified update. Check every returned session and
  reread the committed tip before reporting success. A later invocation
  resumes there and never skips an intervening session.
* `backup` exports the committed journal and captured data even if a newer
  close failed. Keep a missing receipt or stale close visible as an alert.
* `check` independently compares the journal, receipt availability and
  the local backup against the expected date. It never repairs history
  or produces a replacement backup.

The scheduler runs each operation separately. Standard output contains
only a status, exchange dates and fixed local alert codes. A failed or
stale operation exits nonzero. Never print a connection string, account
identifier, digest, path or exception text.
