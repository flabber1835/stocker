# 5.36 · Reconcile a completed Roth session from fresh evidence

This is an offline recovery exercise in the disarmed compound ledger. It
has no order transport, cancellation route, fresh approval, release of a
stop, scheduler or network. Keep [dispatch](aegis-roth-continuous.md)
and [recovery](aegis-roth-checkpoint.md) separate. The normal placement
window and preflight are unchanged.

## What may be checked

A repeated dispatch of a terminal compound opening with fills can only
report that a recheck is needed. The previous proof is historical. Keep
the idempotent fixed-cap and already verified idle queries. A fresh check
can also cover a claimed idle day. An entirely missing day with no plan
remains a separate recovery decision.

Use the latest journaled plan, its independently supplied market and the
verified latest checkpoint, including all earlier sales in a completed
rotation. Every intent must already be fully filled. Never advance an
intermediate rotation, unattempted sibling, cancellation, partial or
UNKNOWN outcome here. Preserve existing holds and the recovery fence.
Require a single writer on the source and verify the account binding,
latest object, pin, exact journal and applicable fence before and after
the two reads. Reject a stale checkpoint or a concurrent state change.
A fenced or already stopped ledger can only be compared, never changed.

For the active synthetic source, a mismatch or failed read must set a
durable stop without replacing existing proofs. A successful recheck
preserves the existing confirmation. Only a fully evidenced final stage
interrupted after the last receipt may acquire its missing inventory
confirmation. Require the existing dispatch cutoff to have passed for
this recovery. A later purchase can never be claimed for this opening.
Check the final time again before committing. Fresh comparison alone
does not grant spending authority or satisfy future opening preflight.
The completed journal must be checkpointed again after a change.

## Before a new compound opening

An ordinary final confirmation and a recovered confirmation have the
same durable representation. Require the same independent checkpoint
read for both. While holding the existing writer and ledger locks, verify
that the latest expected checkpoint matches the entire local journal,
including the final confirmation, account and previous plan's market
lineage. Use the same check as the quiet-session path. Require it before
the first claim on a later date, including an idle claim. Leave initial
formation, fixed-cap exercises and continuation of a same-day rotation
unchanged. A missing, stale, mismatched or unreadable checkpoint refuses
the new claim without changing the previous journal or sending anything.
The owner may still publish a replacement through the existing independent
cold-restore procedure. Restored copies stay fenced. An existing stop or
an unresolved outcome still blocks progress. This is an offline contract
and grants no authority to submit orders.

## Reading the independent account

Use two non-overlapping simulated bulk account batches and two matching
all-status order sweeps, followed by a fresh broker clock. Reserve call
capacity for both histories as well as both open-order reads. Use a
fixed lower bound at the preceding exchange close for both account
activities and all orders. A full 500-order response is inconclusive.
Use the expected private account number, binding UUID, all plan assets
and a separately supplied BIL identity even if the book has no bills.
Require the expected trading day and the exchange calendar. Accept an
open session after minute fifteen or a closed session before the next
exchange open with the correct next open and close. Do not straddle
either bell. Measure at most two seconds from the first request through
the final decision, after the last delivery observation. A retry must
acquire new evidence within its own time interval.

Require no open orders, no planned or pending transfer, known zero
commitments, available long shares and exact cash, buying power and
position identities and quantities. Recompute from beginning inventory
plus every posted fill and sale fee. Do not infer settlement or limited
margin permission. Require two complete all-status histories with
exactly the journaled client and broker IDs, terms, status, timestamps
and fills. Reject unaccounted cancellations even when cash and holdings
agree. Revalidate the complete component history, including the order
and first execution bounds, price, cumulative quantities and economics.
For a positive sale fee require a matching executed USD FEE debit
linked by broker order, asset and symbol to that sale, effective on the
session date. Preserve the exact nanosecond remainder of a posting's
creation time when present. A fee must not predate the sale handoff or
postdate the initial observation. Require one such debit per charged sale. Never deduct the
same fee twice. Hold unrelated, ambiguous or missing postings. A clean
zero-order history must have no activities.

Verify matching and contradictory cases on both active and restored
fixtures, interrupted final confirmation, expiration, competing workers,
cash drift, transfers, partial history, altered identities and archive
changes. This does not qualify a LIVE adapter, close an unclaimed day,
or admit a disputed market input.
