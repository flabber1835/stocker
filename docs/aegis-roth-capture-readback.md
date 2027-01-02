# 5.89 · Read each opening once per paired recovery capture

This change concerns the disarmed paired daily simulator. The existing
[stage checkpoint](aegis-roth-stage-checkpoint.md), archive bytes, retained
history, ownership, capacity limits, order decisions and recovery fence
remain unchanged. A faster bounded capture still needs independent
qualification for long-term rollover.

## Decision

Validate each distinct opening once during one locked capture. Fetch all
of that opening's deliveries in one bounded join to its intents. Require
a one-to-one match to the independently reconstructed requests. Decode
using the same client and broker identity checks as single-order lookup.
Compute daily charges in the original command order, independent of SQL
row order. Require the same fee progression, including both sides, and
the same correspondence to receipts.

The sale and purchase of a rotation share one opening. Require both the
same plan and the same fingerprint before using a validated opening for
the second stage. Verify each event separately, including its request
sequence, issue time, observations, fee statement and exact receipt
placement. Preserve the separate intent issue-time comparison and both
inventory confirmations. Reconcile the previous day's independently
posted fees using the fully validated prior opening and its final daily
charges. Keep the check for reused posting identifiers across the entire
history. Idle days have zero charges.

The validated data lasts only for the current reconstruction, within the
existing writer and transaction boundaries. Acquire it again for any
subsequent capture, including the final cold readback. Keep the original
single-order and incoming-observation checks for ordinary dispatch.
Do not reuse any earlier proof across a clock, storage or broker callback,
a mutation, a commit or another invocation. Preserve full row-version
comparisons around callbacks. No new schema, process cache, storage
permission or trading authority is introduced.

## Qualification

Use disposable PostgreSQL with simulated orders. Compare exact archive
bytes on the primary and a fresh fenced restore. Count the opening and
delivery reads for consecutive captures of a rotation and a later day.
Scramble row order and reject omissions, duplicates, substitutions, wrong
client and broker identities, faulty accruals, chronology changes, altered
pins and reused posting identifiers. Preserve holds and partial orders.
Exercise the same 11-session history used to diagnose repeated work and
compare its terminal digest with the original code. Report measurements
separately from the opening simulation. Keep the unoptimized code if the
change cannot preserve the evidence.
