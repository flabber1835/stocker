# Preserve broker order evidence during PAPER recovery

Apply the [order evidence rules](rebuild-order-evidence.md) to both sides
on submission, acknowledgement polls, recovery and statement review.
Only the original broker order can confirm a command. Reject non-null
`replaces`, `replaced_by` or `replaced_at` and the broker states `replaced`
and `pending_replace`. Omitted or null replacement fields are compatible
with an original order. Never follow a replacement or release a claim
because of an invalid response.

Reject repeated JSON keys throughout PAPER responses before interpreting
account, activity or order fields. Only a filled order can report a final
fill timestamp. Treat a working order with that timestamp as contradictory.
After a submission, preserve the unresolved intent and original identifier
for a separate lookup. Do not poll past an inconsistent acknowledgement.

If supplied, non-null `canceled_at`, `expired_at` and `failed_at` require
`canceled`, `expired` and `rejected` respectively. A sell must report
`filled` exactly when the full requested quantity has executed. A canceled
or expired order can still report a partial execution. On a contradiction,
keep the order UNKNOWN and stop before polling again or submitting another leg.

Keep the duplicate-key rule in a dependency-free JSON reader. The
PAPER transport, data reader and journal share it without pulling
database coordination into broker response parsing.

If an older journal already recorded a replacement state, preserve
the unresolved command for review. A later lookup cannot clear it.

A sell can remain UNKNOWN after the broker reports a terminal state
because position confirmation is still outstanding. Once recorded,
`filled`, `canceled`, `expired` and `rejected` fix the broker status,
executed quantity, average price and fill timestamp, including zero
execution and absent fields. A zero execution has no average price.
A rejection has no execution. Canceled, expired and rejected orders
have no full-fill timestamp.

Keep the saved intent and submission claim unchanged on a conflict.
Only a consistent lookup by the original client ID can proceed to
position confirmation. A matching position may then resolve the
outcome. Keep the same terminal evidence across backup generations.
Working orders can still accumulate fills under the existing quantity
and gross value checks.
