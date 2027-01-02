# Recovery evidence before each paired simulated order

## Decision

The [paired daily exercise](aegis-roth-paired-dispatch.md) must retain an
independent recovery record of the exact instructions it is about to use.
After a nonempty claim and outside the dispatch lock, use the existing
[checkpoint publisher](aegis-roth-checkpoint.md) and a fresh empty,
permanently fenced restore target. Keep its successfully verified return
value independently. Pass the last retained anchor as the expected parent
for the next publication. Never learn the expected value by asking storage
which generation it has. A failed or ambiguous publication cannot authorize
a new order. Publish again for replacement purchases after a sale, even if
the opening, plan and market have stayed the same.

## New delivery

Under the writer lock, before the first order lookup and fresh account
reads, require the expected anchor, current pin and stored bytes to agree.
Match the complete market, account binding and exact latest stage. Its
archived orders must all be untouched. Require the current history to
extend that record only by the ordered, reconciled fills of this stage.
Keep the stricter equality requirement for prior confirmed openings.
Recheck the archive and local evidence after callbacks before committing
possible delivery, and again within the timed handoff after encoding and
the last clock callback. The final database proof runs last. The original
freshness, funding, permission and manual stop rules all remain in force.

An unavailable or inconsistent checkpoint durably holds new delivery.
Before the first commit the order stays unattempted. After that commit its
outcome remains uncertain and recovery can only look it up. Never block
lookup of an attempted order on archive availability. Confirmation and
no-order sessions retain their existing checks. This exercise assumes
serialized, independent storage and bounded reads. It cannot make storage
and broker delivery atomic. It supplies no production storage, broker
connection, activation or restart permission.

For a partially completed stage, reconstruct the original derived-state
digest with a read-only SQL projection. Reset only the six receipt fields
on the exact filled prefix when calculating that digest. Only project
the scales written by receipt replay, nine places for shares and two
for gross proceeds and fees. A change of scale prevents an exact restore.
Compare receipts and deliveries separately against the ordered history. Keep the
existing archive format. Take a row-version snapshot around the full check
before acquiring fresh evidence. Repeat the inexpensive row comparison
before marking and at handoff, allowing only the one delivery update.
Compare the projected canonical archive bytes, including timestamp offsets
and decimal precision. Require exactly the delivery row version returned
by the marker update at handoff. This avoids a full journal replay inside
the fresh account read window.

## Work within a single capture

Build the validated journal image and its canonical bytes together. Pass
the image directly into the execution archive builder during that same
database check. Keep both byte limits and all event, receipt, conflict,
settlement and delivery checks. Only the in-process builder may use this
shortcut. External bytes and independent restores still require full
decoding, verification and replay. Retain no snapshot between calls.

For the stage comparison alone, compute the state digest once with the
exact prefix projection above. Check the current history and deliveries
in full before comparing the reconstructed original bytes. Keep this
intermediate image private to the comparison. Every published capture
uses the ordinary unprojected state.

For already canonical two-place money and nine-place share quantities,
skip decimal rescaling only when it would be an exact identity in the
current exponent range. Keep positive canonical zero, validation and
the existing quantization path for all other inputs. The archive bytes,
order limits, timing budgets and recovery rules stay unchanged.
