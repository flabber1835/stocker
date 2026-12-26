# Scheduling Testudo recovery copies

Keep the scheduler's exclusive Testudo writer lock throughout export,
publication and recording the pin. This protects research inputs and
the shadow journal. The collector can independently append captures.
The exporter freezes its database snapshot, then checks the file index.
The service checks receipt digests again before sealing the handoff.
A changed receipt set requires a retry. The service also locks the
private work directory itself against competing backup and health calls.
Provision that directory and its separate `vault` child with mode 0700.
Use a different file for the scheduler lock.

Before calling the [local backup](rebuild-testudo-operations.md), place
the complete [export](rebuild-testudo-archive.md) and its digest together
in `testudo-pending` under the work directory. An interrupted publication
can therefore be retried using exactly those bytes. Finish the pending
operation before another day. After success atomically replace the private
`testudo-pins.json` file outside the vault. Retain all trusted pins and
all published generations. Only after that commit may the worker discard
its temporary pending copy. Before retrying, require the vault to match
the trusted set before publication or that set plus the pending generation.
An identical retry adds no new pin. Check each manifest against its pin, identity,
dates and capture status before rotation. An unrecognized generation,
conflicting manifest or missing trusted pin requires review.

Use the shadow origin as the identity for every copy. A repeated request
for the same day checks the existing generation instead of taking a new
timestamped database dump. Match the original checkpoint, rolling inputs,
boundary and dated receipts. A new due receipt or an advanced journal close
can improve a same-day generation subject to the usual retention checks.

Supply the independently expected exchange day to the health check. Report
an absent day, an unfinished handoff, a damaged latest backup, low storage,
a missing collection or a stale close locally. The historical seed alone
may lack a dated receipt when it is the expected close. Keep every other
warning, including low storage before the first backup. The host owns the
schedule and notification policy. This service has no account interface,
network transport or trading authority.
