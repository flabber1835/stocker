# Windows observations for Caesar’s Palace

Use the Dell as an independent observer. The monitor never starts a
stopped guest intentionally, restarts a service, changes timers or
submits orders. It does not treat absence of a Linux report as success.

The optional Windows publisher uses Node 24.2 or newer alongside the
mobile server. Run the collector only as the Windows owner. Keep
`rebuild/deploy`, `rebuild/mobile/view.mjs` and the capacity scripts
at their relative locations. Supply the private absolute Linux release,
state and mobile configuration paths, the 40-character release revision
and the expected opening mode. Keep opening checks in disabled mode
unless separately authorized. Only paths go on the command line.

Before any guest work, list running distributions with a five-second
deadline. Only a running Ubuntu qualifies. A simultaneous shutdown can
race this observation. Run the Linux health check, private mobile report
and capacity check in parallel. Bound each command and the output.
Pass only an empty environment and fixed executable path inside Linux.
Use a 30-second Windows limit for health, 90 seconds for the mobile
report and 30 seconds for capacity. Keep the probe output private.

Validate the mobile snapshot against the same schema the HTTP service
uses. Append the seven expected Linux checks in order and one storage
check. Missing or malformed health results yield a failed check.
Preserve the original observation time. Never pass through errors or
command output. If Ubuntu or the snapshot is unavailable, publish a
current failed Dell check with no positions, plan or fills. This gives
the operator a visible failure while replacing any old financial data.
The HTTP service checks age independently.
