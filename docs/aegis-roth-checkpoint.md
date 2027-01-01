# Offline Roth checkpoint drill

This implements the [5.18 recovery boundary](aegis-roth-continuous.md).
Retain the existing vault format. The caller supplies an initialized,
unfenced disposable source, a different initialized empty disposable
target, the exact market and binding, and an independently retained
expected anchor. Only the initial publication can start without a prior
anchor. A storage listing is never evidence of the latest generation.

Use separate synthetic objects for immutable bytes and compare-and-swap
of the latest pin. Verify both the independently expected predecessor and
the prior object. Recover the actual bytes read back from storage into
the empty target before advancing the pin. Check the permanent fence,
journal readback, source and pin. Recheck all after publication. A replay
with identical bytes still requires a fresh cold restore and keeps its
original anchor. The publisher never deletes objects or rewinds a pin
when acknowledgement is uncertain.

The publisher shares dispatch's session advisory lock. A busy writer
rejects a competing publication before any storage operation. Once acquired,
a failed publication on a verified disposable writer sets a persistent
checkpoint hold while preserving any earlier incident. The independent
manual stop remains available throughout the drill. A broken database
connection can prevent writing the hold and must be treated as an
unresolved failure. Neither a successful publication nor an independent
restore can release a hold or grant trading permission. No production
storage, production account or scheduler participates.

## 5.61 · Restarting the offline drill

Exercise the same interfaces with two separate, disposable, owner-private
Linux directories. The test harness supplies stable local directories and
retains the expected anchor independently of both. Initialize only empty,
disjoint roots outside other archives. Identify each as a private archive
and bind the pair with distinct immutable role records and a common random
identifier. Reopening never initializes or repairs either root. A missing
or malformed latest record is a failure even on the very first publication.
Only an explicitly initialized empty record means no prior generation.

Use the existing no-replace, synced archive record primitive for immutable
objects. Verify the content address on every read and write. Keep the latest
record separate and bounded. Serialize its compare-and-swap with a directory
lock, require an exact predecessor and the next sequence for the same account
and mandate, sync the candidate, replace atomically, sync the directory and
read it back. A crash before replacement can leave an unreferenced object.
A lost acknowledgement after replacement must preserve the winning record.
Neither case authorizes choosing an object from a listing or resetting the
latest record. The publisher still owns the cold replay and the stop on error.

After the final storage callbacks, recheck both the permanent fence and the
restored journal in one transaction under the gate lock before returning success
from publication or recovery. A failure after advancement leaves the pin in
place. A process restart must be able to recover into a new blank fixture
with the exact independent anchor and market input and remain disarmed.
This models process loss and cooperative writers on a local filesystem.
It provides no evidence of NAS durability, off-host pin retention, power-loss
behavior or the safety of restarting a production writer. Keep the sealed
5.19 installation unchanged.
