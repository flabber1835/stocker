# Idle verifier and dashboard publication

An unchanged review observation returns a current observation and an acknowledgement
token when eligible. The durable review head records changes to signed review state.
Keep its last material write time. Compare all fields other than that write time,
under the existing row lock, after deriving events, active facts, notices, and the
view fingerprint. A changed view still writes even if it appends no event.
Explicit acknowledgement and component, restart and failure records retain their
existing writes and clocks.

Keep the native SHADOW subject and its signed receipt format byte compatible.
For an ordinary verifier subject calculation, PostgreSQL folds the same bounded,
ordered physical cursor and publication versions into the existing canonical
subject hash. The original reader remains the compatibility path for databases
with encodings or cursor names outside the verified compact encoder's domain.
Use the original inventory for publication handoffs that need a hypothetical
predecessor. Keep the same limits, namespace rules, identity fields and original
receipts. A count, revision number or maximum sequence alone cannot replace an
inventory. Qualify the native encoding against the original bytes, including
shadowed names, non-ASCII, punctuation and control characters, and check that
same-count replacement invalidates old evidence.

Reuse successful component catalog proof inside an explicitly bounded,
caller-owned repeatable-read, read-only snapshot. A reused proof is tied to that
connection, transaction, schema path, database role, replication mode and
catalog encoding settings. Persist no transaction frame while waiting. Preserve
the 30-second dual-clock limit, refuse use with an assigned transaction ID and
retry full comparison when the frame changes. Never reuse the read frame across
the independent publication fence.

The verifier still reads its inputs and progresses the existing liveness reader
at the configured deadlines. Renew the longer-lived owner row on its own bounded
timer and retain the original absolute ownership deadline between those renewals.
An unavailable ownership check, changed owner or expired ownership fails closed.
The existing owner session lock remains with the verifier connection.
Reuse that connection for synchronous subject polling with a new short read-only
transaction for each poll. Roll it back before admitting or waiting for any
observer. Queue admission and observer workers keep independent fresh sessions.
The persistent fast projection collector keeps one role-owned connection for
its serial calls. Collection and the final publication fence still use distinct
transactions. A broken connection is replaced on the next independently
admitted call, and the worker closes its connection at shutdown.

Signed facts keep their original observation and expiry. Skip a repeat receipt
write when its full envelope and metadata are identical. When an early wake
recollects an eligible scheduled-wait dashboard with identical source and
review content, keep the exact committed publication within its original
expiry. Only publication and review response timestamps and the response token
may differ. The timestamp of an empty readiness diagnostic may also differ
when the diagnostic records only the initial CHECK and no handoff exists.
The retained lease, evidence and actual readiness progress clocks still
participate in comparison. Confirm the persisted row version and require enough remaining
time for another full fast collection. Fast publication continues to require a
fresh coherent write fence, a current authenticated FULL head, and the genuine
current owner. Do not infer that a complete dashboard is
unchanged from the two financial revision rows. Backup proof, alert delivery,
subscription outcomes, late authority, SHADOW liveness and source-progress inputs
have independent clocks. Their existing bounded reconciliation applies until all
of these dependencies have durable, tested change signals.

PARKED is a dashboard-only progress term with its own native expiry. Bind the
holder, fence, generation and due time to the dashboard PAPER subject. A
completed, abandoned or expired park withdraws that display proof. Read the
active lease through the separate existing authority field, so the parked term
cannot establish current opening transport or a fresh financial receipt.
Read parked progress only after observing an expressly released lease. This
keeps ordinary active coordinates independent of the service-instance table.
Verify the same holder, fence and generation when reading the parked row.

## Foreground dashboard refresh and publication locking

The operator dashboard requests fresh status every five seconds while it is
visible and online. An earlier evidence deadline can still bring that read
forward under the existing bounded retry rules. A longer parked proof must
not slow the visible heartbeat. Hidden pages do not poll. The browser continues
to show actual elapsed age and withdraws current claims at their original
deadlines. The five-second requests only read the dashboard through its
ordinary HTTP path. The background verifier and scheduler keep their own
independent work deadlines. The foreground interval belongs to the versioned
browser controller. An open dashboard adopts an interval change when it next
accepts a current response from the new controller.

The publication fence waits for owner writers before its first snapshot and
locks only the exact revision and receipt rows it uses. A dashboard publication
must not block an ordinary update to a native revision value. Verify the input
versions in the same repeatable-read snapshot before writing the dashboard
receipt. The read-only collection phase retains its bounded catalog reuse.
