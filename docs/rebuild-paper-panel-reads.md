# RC1 opening panel reads

Use the same publication check during automatic input construction,
supervised preview, approval and the final snapshot before dispatch.
Verify the owner, closing mark, checkpoint and action parent against the
same published close and its prepared predecessor in one database snapshot.
Keep original-order reconciliation independent of the current publication.

The [PAPER input builder](rebuild-paper-inputs.md) takes independent
read-only, repeatable snapshots before and after the broker observation.
The review takes two more, and the final opening check takes another.
Read and hash the full rolling panel once for the decision and preview
within each of these snapshots. A separate BIL valuation during the
initial integrity replay still performs its own check.

The first snapshot checks the full panel before any broker read. For
the second, use the capture digest that the preview has just verified
to check the same publication, simulator mark and checkpoint. Only the
digest and compiled proposal travel between helpers. No caller supplies
panel bytes and no cached result survives the transaction. The comparison
of publication identities across observations remains mandatory.

Each opening preview reads the current panel and verifies the publication
date and digest. Continuing sessions restore the panel and check the
dated catalog and listing identities. Formation also verifies the bytes
even though it has no continuing identities. Keep the standalone rehearsal
preview and dashboard contracts unchanged.

For a continuing decision without a BIL holding this reduces nine full
panel transfers and hashes to five. This is a count of work, independent
of machine speed. No account observation, dispute check, independent
snapshot or final authorization check is removed.
