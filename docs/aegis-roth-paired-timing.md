# 5.88 · Elapsed evidence time and paired rotation capacity

For the first cash-funded basket see [formation timing](aegis-roth-formation-window.md).

This design applies only to the disarmed simulator and the matching offline
recovery comparison. It gives no permission to connect a sender, change a
schedule, reuse sale proceeds or trade. The existing [opening capacity
contract](aegis-roth-opening-capacity.md) continues to apply.

## Stop stale work before marking an order

Track elapsed time from the start of the paired read through the final
delivery proof. Anchor each UTC sample to a monotonic reading taken before
calling the clock. Between samples, use the latest time implied by any
anchor and elapsed monotonic time, rounding up to the next microsecond.
This charges a slow checkpoint read even when a clock stalls after a long
broker read. Overlapping clock advances between callbacks count only once.
A blocking clock callback can conservatively overstate elapsed time if it
samples UTC at the end of the wait.
Reject reversed time. Never replace a journal timestamp with a projection.

After verifying the checkpoint and operator gate, test this bound before
writing the first possible-delivery marker. Expired evidence keeps the
intent ready and records a hold. Charge commit, renewed eligibility,
encoding and the final proof to the same budget. Expiry after commit
preserves uncertainty and prohibits submission. Keep the final database
proof after every storage callback. Allow at most two seconds from the
start of acquisition and require time strictly before each applicable
reservation, sale and session deadline. A provisional paired confirmation
must finish strictly before its read reservation expires. Previously attempted orders still
require independent lookup even after a deadline or stop.

## Admit both stages together

The original seven-second group estimate admits a BIL sale with 304 seconds
left, then the December 29 PAPER replay runs out of time at stock 18 of 20.
Add a second veto to the paired simulator. Keep the original limit for the
claim and every remaining sale, including the quiet minute and the rolling
150-call allowance. Use the earlier of the two limits.

Project a full serial opening from the immutable plan. Include the quiet
minute, each claim and confirmation, two activity pages per sample, both
order sweeps and up to four polls. Use a 1.5-second read, a seven-second
checkpoint allowance after each claim and half a second for preflight before
each order. Charge the measured December 29 completion sequence in order,
cycling continuously across sales and buys. Allow four seconds for posting
and at least 10.409 seconds from a fill to the next submission. Count
posting and intervening reads toward that spacing. The publication and
preflight allowances are stress inputs, not measured service guarantees.

For a claim or sale, require enough time for both the projected tail
through final inventory confirmation and every later sale's original veto
at its projected offset. Count completed sales from the sealed plan and
verified remaining intents. Partial fills and polls never advance that
index. Before a new sale and in cold comparison of a sale stage, check the
original claim as well as the remaining sale deadline. A checkpoint created
under an older timing rule may already be too late. Use the earliest
possible send when the exact instant is unavailable. A matching cold
comparison cannot establish the actual handoff time. Preserve actual
receipts and the independent lookup path. Keep unpaired simulations unchanged.

This second scenario tests specific historical delays. It cannot predict
an actual fill, guarantee capacity under different delays, or replace the
in-session pacer. Slower work can still interrupt a started rotation.
Require separate measured end-to-end qualification, including growth in
journal and recovery costs, before considering actual use.

In the cooling-slot economic replay, use a deterministic monotonic clock
alongside the synthetic 1.4-second account read. This keeps the simulated
budget independent of coverage instrumentation and host load. Charge
positive time for local work and exercise a delayed final encoding that
must stop before delivery. Keep the actual paired clock and every
production deadline unchanged.

## Check time again after the sale

In the offline exercise a pause after selling BIL allowed a basket of
20 stocks to start with only 98.5 seconds left. Even with instant fills
the 19 intervals in the simulator's spacing scenario need 197.771 seconds.

Before recording the replacement claim and at each new paired purchase
of a rotation, require enough time for the remaining part of the same
continuous PAPER projection through the final inventory comparison.
Record the second stage's claim and handoffs while projecting both stages.
Keep the original fill indices, rolling call budget and checkpoint cost
after the purchase claim. Advance the purchase index only for completed
fills. Equality is too late. A missed limit records rotation_capacity.
Check the original claim on reentry, including in a restored comparison.
Apply the same handoff test to the earliest possible time in cold review.
A match only counts possible fills and never grants authority.

Keep the existing independent restart forecasts at sale admission and
at each sale. Adding another quiet minute for each uninterrupted purchase
would change the sale budget, including a 49.371 second increase for
one sale and 20 purchases. The caller still has to budget an actual
restart with a new pacer and reserve all calls. Preserve ordinary cash
formation, sales without purchases, unpaired tests, permission checks,
and lookup of attempted orders even after expiry. A stop following a
sale or a partial purchase basket leaves the reconciled positions and
cash for review. It cannot reverse fills or ensure timely completion.
