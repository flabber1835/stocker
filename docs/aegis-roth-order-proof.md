# 5.35 · Bind contradictory order evidence in the offline Roth simulator

The PAPER order proof tests reject contradictions even when a reply looks
plausible in isolation. In the synthetic compounding opening, changing the
first reply's account, adding a contradictory order ID or a submission
timestamp two days in the future, or supplying conflicting client IDs on
its two activities still allowed all twenty simulated orders and a cold
restore. Require the following checks before progressing past that order.

## Identities

Use the immutable account and command as the authority. An order reply
must still have a primary broker UUID and the expected client, asset,
symbol, side and terms. When present, account_id must exactly equal the
intent account and order_id must match the primary broker UUID. An
explicit null identity is contradictory. Reject malformed replies through
the existing incident path, retaining a bounded fingerprint and the
original unresolved intent. Do not introduce another submission.

Keep the optional client_order_id of each fill activity. When supplied,
require nonempty bounded text and compare every partial and final value
against the client ID derived from the journaled command. A missing
expected client cannot corroborate a supplied ID. The activity ID and
broker order UUID remain distinct. An absent optional field alone does
not invalidate older fixtures. No inference from ticker, quantity or a
peer echo can replace the expected identity.

## Chronology, restart and replay

For the synthetic transport use one UTC clock with no invented skew
allowance. Preserve explicit creation and submission instants separately
at the same nanosecond precision as fills. Null or omitted optional times
give no new evidence. When supplied they must be well formed, be no
earlier than the actual attempt (or original issuance for older fixtures
without a handoff record), and no later than the available receipt time,
session close or any known fill of that order. Check the first component
of a split execution as well as the final fill. Do not infer an order
between creation and submission, or apply the dispatch cutoff to the
arrival of a late fill. The existing opening window remains unchanged.

Carry each prior timestamp across replies that omit it. A changed value
or newly supplied timestamp inconsistent with earlier observed execution
cannot replace the previous evidence. Check stored evidence at reuse,
checkpoint comparison and recovery. Omit absent optional fields from
canonical images so previous images remain readable. A rejected answer
must remain recoverable under a durable hold with no authority to send.

Keep the earliest known upper bound on the first execution with each
positive observation. Use the earliest precise fill instant or the time
a positive quantity was observed, whichever is earlier. A receipt time
only bounds execution. It cannot substitute for an actual missing fill
instant. Later replies can tighten the bound but cannot remove or advance
it. Check carried times after merging omitted fields, preserve the raw
decoded answer separately on a conflict, and recheck the bound against
prior partial receipts during replay. An older fenced archive without
this field gains no additional precision or authority.

Carry that bound into the independent activity check. The first component
in cumulative quantity order must have executed by the earliest positive
observation, even when the last execution and total cost match exactly.
An earlier execution is possible when the first poll already reported
several fills. Apply the journal's inclusive session close to an observed
execution even when the fee is missing and no receipt can yet be made.
The poll reporting a valid execution may arrive later.

Creation also precedes the first observed acknowledgment, even when it
reported zero shares. Retain that first local observation time on timed
deliveries. It does not constrain a later submission of a queued order.
Recheck a confirmed compound predecessor's deliveries before using the
prior book, including its original per-command issue times.

If a positive cumulative quantity arrives without a fill time, retain
when that quantity was first observed. Repeated untimed replies cannot
extend the deadline for the missing execution timestamp. An eventual
timestamp for that same quantity must fit the bound. A larger quantity
can include later fills and starts its own check.

## Terminal evidence before another simulated order

Apply the PAPER consistency rule when decoding the first acknowledgment,
every lookup and reconciliation, before an observation can enter the
journal. A response marked filled after a partial could previously also
report an expiration, cancellation, failure or replacement and release the
next purchase. The later independent history check was too late.

Accept omitted currency or explicit USD only. An omitted or null terminal
timestamp adds no evidence. A non-null canceled_at, expired_at or failed_at
requires respectively canceled, expired or rejected status and a valid UTC
instant no earlier than any order creation, submission or execution time
supplied in the same response or its fill supplement. Never accept
replacement evidence. These fields can veto an observation. They do not
establish an execution time, principal, receipt or permission to retry.
Retain existing journal formats. A valid terminal partial remains stopped.

Route contradictions through the existing invalid-order incident. A reply
lost to that check leaves the original attempt unresolved or its prior
partial intact. A later consistent lookup cannot release the hold or
authorize its sibling. Verify that an independent restore preserves this
boundary. Use only synthetic orders.

## Scope and proof

Use the existing offline simulator, synthetic account, private test
databases and immutable fixture receipts. Reproduce each first-order
contradiction and prove the stop before a second send, including after a
cold restore. Test matching, absent, partial, late and conflicting
evidence. Keep exact debit, principal, funding, UNKNOWN and owner-stop
rules unchanged. This does not qualify a LIVE transport, relax average
price matching, implement missed-session recovery, install software,
modify a schedule, read an account or enable orders.
