# Continuous Roth operations, starting with a disarmed qualification

January 4, 2027 is the target start of a continuing Aegis Max mandate.
Form once from verified cash, then carry the actual reconciled account into
each next exchange session. Leave the model, history and controller
independent of the account. Retain prior raw closes, fractional dollar DAY
purchases, fractional share DAY sales, BIL, long-only exposure and no credit.
See [the trading day](rebuild-trading-day.md), [prior closes](aegis-roth-paper-pricing.md)
and [the held journal](aegis-roth-execution.md).

## Release boundary

Qualify the following changes together while disabled. The current 5.15
observer, its safety checks and its schedules stay in place. A reviewed
build may be staged separately under AegisSvc. No elevated trade permission,
live order connection, brokerage change, automatic activation, liquidation,
manual close or new timer follows from installation. Use a synthetic peer
and an isolated PostgreSQL database for all order exercises. Keep historical
fixed-cap cases and recovery software available. A new owner decision and a
separately reviewed LIVE change must bind the production writer to the exact
account, package, independent controls and authorized dates. Never switch
an exercise ledger into production.

## 5.16 Order handling

One account writer owns the immutable opening and ordered intent group.
Use the existing identity, journal, strict wire codec and transaction locks.
Advance at most one order per step. An accepted order is still pending.
Check outstanding work by its original identity even after a stop or the
window closes. If the outcome is uncertain, never submit that identity
again. A missing lookup cannot prove non-delivery. Partial fills, absent
fee evidence or open orders prevent the next dispatch. Rejects, contradictory
evidence or ambiguous submission require review. An operator stop spans
restarts and never cancels an order. Do not infer a stop release from a fill.

Pin each delivery marker in UTC after the preceding observation. Preserve
the receipt observation time. Investigate any fill outside that range,
including clock skew. Match broker UUIDs and economics against the journal
at each advance and restore. A session advisory lock spans the gap between
the possible-delivery commit and sending, independent of the operator stop.
The legacy fixed-cap exercise has no clock fields. Compound sessions
require the stepped dispatcher and its timestamped delivery records.
Exclude the fixed-cap entry points for confirmation, recovery, cancellation
and retirement from compound operation. A later stage must follow the
preceding observation, including across the sale and replacement boundary.
Apply the same ordering to recovery and require fresh inventory after each fill.

For a new dispatch require a verified, filled prefix and untouched suffix.
Reconcile actual cash, available funds, securities and cumulative fills.
Read fresh evidence for each dispatch, respecting the two-second window
and exchange calendar. Recheck before the durable possible-delivery marker
and again under the stop lock before sending. Serialize competing workers.
Keep the first stage immutable. No recovery of an older stage or missed
window can authorize a new order. A verified sell stage and posted funds
are prerequisites for replacement purchases. Any future network adapter
is restricted to fixed Alpaca order routes and may never replay a POST.

## 5.17 Capital and transfers

Require a distinct opt-in to compounding. Bind initial capital once to
verified available cash with no positions or outside obligations. Require
each later allocation to derive capacity from reconciled predecessor
quantities at sealed close marks plus cash less known commitments. Keep
spendable cash and exposure budgets separate. Neither appreciation nor a
loss sets a reason to liquidate. Carry fees, dividends and other validated
activities once with their original identities. Validate previous holdings
including exits as well as new targets, with stable broker IDs. Allow
changing intraday valuations without overlooking a change in inventory,
restrictions, reservations or funding.

The owner suspends trading before every external transfer. Reconcile all
outstanding activity first. After settlement, require reconciliation and
owner approval of the revised capital before resumption. Never treat an
unexplained deposit as return, a missing transfer field as zero, reported
buying power as settlement, or a 1x setting as proof of limited margin.
Reuse posted net proceeds only with verified permission, confirmed final
fills and available funds. The owner chose a persistent hold for review
when a purchase needs unavailable proceeds or eligibility is unverified.
Require a separate fresh positive eligibility check at the purchase claim
and each replacement purchase. Never automatically retry the purchase the
following day. A hold cannot prevent a late fill.

## 5.18 Evidence and recovery

Preserve the first incident. Monitor and reconcile pending orders during
a hold. Compare stable account facts separately from intraday price changes.
A complete, verified account checkpoint must include the binding, market
lineage, intents, delivery markers, observations, fees, inventory confirmations,
activities and stops. Restore in an empty permanently fenced database.
Recompute proofs and compare with an independent latest checkpoint. Reject
stale, truncated, divergent or foreign histories. Preserve compatibility with
the earlier synthetic archive, or label a new format and reject mismatches.
The current NAS operations receipt proves a drill only. Never publish
synthetic funds to the account archive. See [the recovery boundary](aegis-roth-integration.md).

Supply separate immutable storage and latest-pin interfaces for the drill.
Commit an image only after exact readback and cold replay in a different
empty database. Advance the separate pin only if the prior anchor still
matches, then verify the pin and source again. Keep all prior objects.
Do not let a failed check or an old anchor authorize another dispatch.
Test with independent synthetic stores. Production stores and activation
remain outside this installation.

## 5.19 Launch evidence

Test a multi-order formation, acknowledgement before fill, partial and late
fills, an interrupted response, competing workers, a transfer, stale inputs,
a stop between orders, an unchanged session, growth, a loss, a rotation,
funding shortfalls and cold restore. Add the new cases to required CI.
Install only verified, reviewed bytes in a separate disarmed location,
with narrow service permissions and repeatable readback. Preserve existing
deployments and the closed gate. Check alert delivery separately from
enforcement.

Before any LIVE launch require the independent December 31 capture and
matching NAS restore, signed-out reboot proof, reviewed exclusive control,
an effective independent stop, proven real funding and journal continuity,
and a current in-window drill and observation. Only 06:32 inclusive to
06:45 exclusive Pacific on the applicable normal opening qualifies. No late
start, no carry of an old witness and no order without separate LIVE approval.
Any unproven requirement remains a launch blocker.
