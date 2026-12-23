# Check the broker opening window and asset identity

For RC1 submissions, both the local clock and the broker clock must be
inside the exchange session's first 15 minutes. For each new leg, bound
the existing monotonic deadline by the broker's remaining opening time,
measured from before the clock request. Keep the market-close guard.
Existing order lookups remain available after the cutoff.

When a planned leg is bound to an asset ID, require any ID supplied on
the order response or individual fill to match that asset. An explicit
null or contradiction cannot confirm the order. An omitted ID retains
the existing checks on the frozen plan, asset lookup, order identity,
session, symbol, terms and quantities. Preserve uncertain intents for
lookup and never infer a failed submission from mismatched evidence.

## Final dispatch and continued evidence

For RC1, require the approved asset UUID on the matching held position
when increasing or reducing it and when checking remaining shares.
The directory check alone cannot vouch for a separate position response.
Keep the stricter of the local and broker-derived monotonic deadlines
through the last authorization read. Recheck immediately before handing
each order to the client. For supervised and guarded RC1 buys and sales keep the owner
returned by the current local claim only for this submission. If the
final check refuses handover permission, automatic permission or the
market deadline before calling the client, record the actual refusal as
blocked and unsent. Require the unchanged original UNKNOWN intent and
the same client order ID, approval and owner. Release that claim and
record the refusal together in one synchronous local transaction.

Never reconstruct the owner on restart. If the evidence differs, a
commit is uncertain or the client was called, keep UNKNOWN and the
claim for supervised reconciliation. An identical error from transport
cannot establish a local refusal. The new record grants no retry or
verification authority. Apply the existing past-session review before
excluding it.

For every later lookup preserve an observed fill timestamp and the
average price at unchanged positive quantity. An increase in quantity
may change the average. A conflict must leave the original journal
unchanged, allowing a later consistent lookup and a verified backup.

## Working fills during guarded confirmation

A lookup can report a strictly partial execution with a same-session
fill timestamp before the final response. This observation cannot be
saved as a receipt or prove a fill. Only after a durable working
acknowledgement, allow another read inside the existing confirmation
budget when this timestamp is the only inconsistency. Require original
identity, terms, positive quantity and price, and strictly less than
the submitted shares or dollars. Refuse replacements or conflicting
terminal fields. Check later progress against the largest quantity and
cumulative value observed in this invocation, including any interim
observation. Never pass a corrected response to reconciliation.

Keep the original journal and claim until normal evidence arrives.
If time or lookups run out, return UNKNOWN with the mismatch reason.
No restart, additional submission, or relaxation for final orders follows.

## Repeating average prices on independently reported fills

For an executed RC1 leg, compare the sum of distinct execution quantities
and their gross values to the original receipt. Exact equality remains
mandatory for one fill and for every weighted average representable by
a finite decimal. For two or more executions whose exact weighted mean
has a repeating decimal, accept the nearest half-even value at the
receipt's recorded precision only when at least six decimal places
remain in its canonical representation. Reject a one-unit discrepancy
in the last digit. Never reconstruct precision lost by normalization.

Require the actual gross value and the receipt's quantity times price
to round to identical USD cents, half even. A half-cent boundary can
therefore block an otherwise consistent mean. Keep the original identity,
status, quantity, authorization, posted cash, funding and position checks.
Perform this comparison only at account reconciliation, including a
reviewed terminal partial. Never apply it to order lookup, spending
limits or submission. Do not change a receipt, infer an unobserved fill,
or use the rounded mean to clear an UNKNOWN.
