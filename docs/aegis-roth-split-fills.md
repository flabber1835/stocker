# 5.31 · Verify split executions in the offline formation exercise

The formation simulator used to assume exactly one activity per purchase.
When a completed synthetic order was divided into two correct activities,
the second order stopped despite matching cash, quantity and principal.
[Alpaca's trade activity fields](https://docs.alpaca.markets/us/docs/account-activities)
distinguish a partial execution from a final one. The schema alone does
not establish live precision or which optional identifiers will be present.
Qualify only synthetic, fully evidenced executions. No network, account,
live adapter, increased spending permission or schedule change is included.

## Independent matching

Add a pure comparison in the private inventory module. For one already
validated paired snapshot and a tuple of known completed orders, require
an exact match for every activity. Each order carries its UUID, asset UUID,
symbol, side, total quantity, reported average price, cent gross, dispatch
time and final fill instant including nanosecond remainder. Bind orders to
activities by broker order ID. Require unique activity IDs, explicit asset
identity and symbol, matching side and disjoint order identities. Reject
other activity types, missing executions, duplicate or extra rows, and
missing identity fields. Cash, position, permission and fee checks stay
separate. No broker data crosses into the model.

Use cumulative executed quantity to reconstruct each order, independent
of response order. Require positive increments, continuous cumulative
quantities, exact remaining quantities, partial events before a single
terminal event and zero remaining on that event. Require nondecreasing
execution instants from dispatch through the exact reported final fill
and no event after the observation. Require the sum of quantity times
execution price to equal total quantity times reported average exactly
under sufficient decimal precision. Round the sum to cents once, half
even, and compare to the expected principal. No blanket tolerance or
inference of a missing price, quantity, timestamp, asset or partial.
Unexplained broker rounding still requires review. This qualification
does not change partial order decoding or terminal receipt semantics.

## Integrated exercise

The synthetic opening has a closed history beginning with no activity.
Freeze each expected order after the filled poll using the committed
delivery and its immutable intent. A coordinated change to the peer's
order and all its activities must still contradict that journal record.
All newly observed activity IDs must belong to the latest filled order,
and all its component fills must be new. Keep the rolling history checks,
complete paired reads and exact inventory and cash confirmation. A failed
comparison must hold before another order and survive a cold restore.
Exercise reversed responses, same-instant fills, different prices whose
weighted average is exact, and contradictory rows. Keep real cash disabled.
