# Scheduler and maintenance audit repair

The December 7 local PAPER patch follows the existing backed coordinator, using the
installed application receipt as its predecessor. It preserves immutable cycle and
command identity, broker outcome classification, authority and backup policy.

The production callback gets one monotonic budget starting before database
registration and child startup. Process-group startup and result acceptance both use
the remaining budget. The worker receives a bounded framed result without blocking
its event loop, including when a child pauses partway through the result. A late or
truncated result earns no success. The existing watchdog and process-group cleanup
remain independent backstops.

An obligation the last tick reported waiting for stays eligible when it becomes
due during that iteration. Retry, preparation and opening boundaries retain their
stored times. The next tick revalidates the obligation under ordinary ownership
and time gates.

The collector starts a separate fill scheduling lane when both fill and account
collection are enabled. Each lane owns its read-only admission connection and
supervises its own bounded child and failed-result cleanup. Account display and
issuer work share their existing lane. The fill collector keeps its own rotation,
authentication and idempotent publication. Both lanes stop together.
The owner may cancel an in-flight supervisor observation during shutdown.
That cancellation ends the lane quietly. An independently failed observation
still reports its original bounded diagnostic if shutdown arrives concurrently.
Once stopping, the collector skips launching a failure-recording child.

Optional backup retention rechecks the database clock, exchange boundary and
active callback/publisher reservations after chain verification and the continuity
checkpoint. The private retention worker checks the admitted deadline after
acquiring the media lock and before beginning housekeeping. A deferred pass keeps
its original due state and the already-produced chain evidence.

Explicit server cursor names inside the generated namespace participate in the same
connection-local reservation accounting. Automatic allocation never selects an
explicitly held name. Preserve HOLD cleanup and explicit cursor names.

The allocator lives in a source file included in the economic read witness.
Authenticate both the prior allocator and the exact reservation repair against
the existing read contribution, including the Alpaca page compiler's dependency
check. Preserve the historical fixture bytes. A neighboring unreviewed store edit
retains its own contribution. Compare the installed and candidate strategy
identities before application installation.

The signed publication policy uses a separate, exact source witness. The
installed and candidate image fingerprints differ only in the store module.
Map the qualified reservation repair's exact digest to the installed store
digest for this witness. Every other store digest and the other policy modules
retain their actual digests. Keep signature validation, the signed chain root
and the publication receipt chain checks in force. Verify that the qualified
repair preserves the installed policy fingerprint and that a neighboring digest
changes it.

Qualify partial callback frames, late startup, wakes crossing their boundary,
a blocked account with fills due, retention crossing its reservation, and simultaneous
explicit and automatic cursor use. Use disposable PostgreSQL and no broker transport
in regression tests. Preserve the candidate's existing absolute history expiry.
