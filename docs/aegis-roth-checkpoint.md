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
