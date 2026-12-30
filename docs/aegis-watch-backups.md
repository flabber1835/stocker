# External monitoring of Aegis Max backups

For [Release 5](aegis-unattended.md), background tasks replace the
signed-in deployment. Scheduled success requires both the full backup
and a verified portable recovery of the same generation.

The monitor reads the [Windows backup runner's](aegis-backup-windows.md)
local evidence. It never starts the runner, connects to the NAS, opens an
archive, obtains broker credentials or changes a trading decision. Only the
result of verification may leave the computer through the monitoring service.

Use the same weekday schedule as the installed Windows task in
`America/Los_Angeles`, including daylight saving time. The morning slot
starts at 08:20 and the evening slot starts at 17:10. Each has a 30-minute
deadline. Evaluate the most recent slot on the current Pacific date that
started strictly after installation. Never replay yesterday's success or
substitute an evening backup for the morning slot. The slot remains
identifiable after its deadline so the sender can identify missing evidence.

Only a `Backup` started in the first five minutes of that slot qualifies.
The archive's UTC name must identify a generation between the run's start
and its verification. Preserve the precision of Windows UTC timestamps.
Verification must complete by the deadline and cannot be in the future.
These receipts identify a run by time and generation. A manual invocation
of the same Backup action inside the start window has the same evidence.

Read the complete, verified `status.json`, same-generation sealed receipt
and verified drill receipt from the fixed private Windows configuration.
Require the exact compact JSON formats produced by the current runner,
bounded to 4 KiB each. Reject links, alternate paths and changes during a
read. Require matching UTC time, generation, size, archive checksum, Max
lineage and close. The verified receipt must match the complete status
apart from its earlier drill phase. Require a successful offline restore
with trading disabled and no hold, staleness or newer evidence flag. Allow
different close, opening and Testudo shadow dates as the recovery contract
permits. Never count a migration, comparison, isolated drill, incomplete
upload or unverified copy. Missing or inconsistent evidence withholds
success. Check status again after reading both receipts to detect a new run.
