# 5.43 · Keep the complete replay outside the fresh observation interval

A synthetic portfolio with 19 stocks and BIL restored correctly after
252 sessions. Local checks after delivery then took about 1.21 seconds.
A 1.5-second acquisition would have exceeded the two-second limit.
Keep the existing limit and scripted boundary cases. These timings are
measurements of disposable fixtures on one machine.

## Offline comparison only

Retain one full validation of the trusted journal, restore fence and
market binding before the first observation. Cover ordinary invested
re-entry, the missed opening and the unresolved last purchase. Check
both ledgers independently for a missing purchase. Retain the advisory
lock, read-committed isolation and writer gate lock. A stop must remain
available throughout acquisition. Never send an order from these paths.

Before interpreting journal state, read a single statement snapshot of
all rows of all twelve tables including gate, fences, stopped records,
receipts, confirmations and earlier sessions. Include a marker for
every relation, even an empty one. Include relation identity, tuple
location, creating transaction and a SHA-256 digest of the complete
PostgreSQL binary row. Exclude lock metadata such as xmax. Reject
missing, extra or replaced relations. Stop above 128,000 rows including
the relation markers. The bound allows six rows per event at the
20,000-event history limit plus headroom for other evidence. This
witness is private, ephemeral and meaningful only inside the same
database transaction. Never persist or restore physical row metadata.

Check again after full validation and before acquiring observations.
After the paired observations check the same witness in one statement
before any provisional confirmation. Require the same full immutable
object, selected market and independently pinned tip before and after.
Do not accept a count, last event, plan digest or cached broker state as
a substitute. Include the database comparison in the freshness window.
After sampling the final time recheck the exact local immutable bytes
and independent tip again. This last operation assumes bounded local
access. Roll back if timing, gate, tip or any input changed.

The single-writer rule remains essential. End-point equality alone
cannot exclude a transient insert followed by deletion. External
storage needs bounded, serialized access before any production use.
The local comparison still scans the history. It cannot extend the
archive limits or replace cold restoration across retained segments.

Prove changes to earlier rows, identical rewrites, omitted tables, new
rows, replacement of the checkpoint, a concurrent stop, lost responses,
expired evidence and failed read-only probes. Count full captures
without using a wall-clock threshold in CI. Keep the long growth
exercise separate from normal CI and repeat on the same machine.
