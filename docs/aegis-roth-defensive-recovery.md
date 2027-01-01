# 5.71 · Cash after defensive sales and transfer review

This is an opt-in change to the disposable compound Roth exercise. Use
simulated orders and independent restores only. The installed reader,
real broker connection, external deposit and withdrawal procedure and
activation boundary stay unchanged. Keep the [continuous mandate](aegis-roth-continuous.md)
and [account inventory](aegis-roth-inventory.md) checks.

## Transfer stop

During formation and subsequent claims a fresh, account-bound positive
transfer flag must commit a stop before an order group is recorded. This
includes idle sessions. Preserve any earlier stop. Clearing the flag, a
retry or a restart cannot clear that stop. Keep pending orders available
for investigation. Use the existing stop in the recovery archive and
require separate owner review. A stale, foreign or malformed reading
cannot prove a transfer or authorize a claim. A user planning a transfer
must still suspend the account before initiating it.

## Defensive BIL policy

Only a synthetic compound mandate opting into `defensive_bill="posted-v1"`
and eligible to reuse posted proceeds may select the new policy. Pin
the same version in the plan for a decline from the preceding confirmed
target to 55% or 0% with stock sales and a single BIL purchase. Never
sell BIL or buy stocks under this rule. Check the prior target and the
shape again on admission and recovery. An absent version preserves
historical serialization, identity and behavior. Unchanged exposure,
mixed purchases, the return to stocks and fixed caps retain their
existing rules. Wealth Core and the exposure decision stay independent.

At admission test the full original allocation against the verified
decision close, capital, cash, commitments and funding constraints. Keep
every sale quantity fixed. A 0% target requires a full stock exit. At
55% subsequent prices may change the realized stock weight. Do not use a
mixture of prior marks and later proceeds to trigger a second reduction.
No tolerance applies to a missing share, unverified funding or an
unexplained penny. No permanent cash reserve or price guarantee follows.

Keep the pre-sale funding permission, posting, order, pacing, timing,
transfer, independent stop and exact inventory checks throughout. After
a sale, an explained change in net proceeds need not fund the full prior
BIL ceiling for the next approved stock sale to proceed. Do not count
an unfilled exit as cash. Confirm all sales independently. At the buy
claim, require exact sale quantities, gross, fees and receipts, exact
posted balances, fresh eligibility and no unresolved order. Gross BIL
capacity is the smaller of the sealed BIL budget and the least of
cash, buying power and eligible funds after commitments. Use the starting
balances plus the verified net receipts. Apply the standard $1 order
allowance once. Below the $2 gross minimum, hold for review. Keep
existing BIL shares, leave surplus as cash and never top up or resubmit.

## Recovery

Keep the original plan immutable. Derive the BIL instruction from the
plan and completed sales, never from a saved purchase amount or a fresh
balance alone. Bind the effective amount to its request and keep the
broker client identity stable. Require agreement at claim, dispatch,
journal replay, paired order comparison and cold restore. An incomplete
sale stage has no purchase identity. Quiet continuation uses the full
budget only as an upper bound and still verifies exact receipt continuity.
An unknown outcome stays unknown. Even a successful comparison of a
missing final BIL response after confirmed sales is review evidence only.
No stop, fence or trading restriction can be lifted by this exercise.

Use disposable PostgreSQL to test both targets, price moves, fees,
posted balances, permission loss, interruption, exact restore, transfers
and legacy replay. Qualify independently before considering a separate
production decision.
