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
each order to the client. If the final guard fails after claim commit,
preserve the unresolved intent and its claim for supervised review.

For every later lookup preserve an observed fill timestamp and the
average price at unchanged positive quantity. An increase in quantity
may change the average. A conflict must leave the original journal
unchanged, allowing a later consistent lookup and a verified backup.
