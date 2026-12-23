# Record the dollars available for fractional purchases

The execution journal owns one funding decision per approved opening with
`fractional-posted-v2` purchases. The proposal specifies gross budgets,
ownership by symbol and the entry slots. Each symbol has one leg. Resolve
priority by new entry slot, then permanent security ID, using the current
PAPER Treasury identity for sorting. Never distribute a shortage pro rata.

Before any buy, finish every sale and prove the complete sale receipts.
Verify the observed cash against approved opening cash plus actual sale
proceeds. Read fresh 1× buying power. Use the
[fractional funding rule](rebuild-posted-sales.md) once for this group.
Each funded buy reserves $1 of headroom and orders at least $1. Sum the
reserved costs as well as checking each fresh balance. No unposted proceeds
are spendable. RC1 cannot attribute a pending debit from a stream. Unexplained
account activity or differences remain a hold.

Under the dedicated lock insert a single receipt into the existing opening
preflight table, including when no purchase qualifies. Bind it to the
account, session, approval, plan, reconciled sales, observed cash, buying
power and ordered decisions. Commit synchronously before the first buy.
Never overwrite the record. A restart checks the recorded decision against
the approval and original sales. A new cash balance cannot revise it.
Derive the same amounts for lookup, statement review, reporting, continuity
and restore. A missing receipt after a purchase attempt is a discrepancy.

The approved sequence determines client order IDs even when some buys have
no available funds. Only strictly positive funded amounts can create orders
or claims. Treat unfunded purchases as deferred and carry eligible gross
balances to the next decision. A zero amount never represents a fill.
Only actual reconciled debits reduce statement cash. Keep any surplus until
a later approved purchase. A fresh posting cannot authorize a second buy.

For a fully filled fractional-posted-v2 purchase, Alpaca can debit one
cent less than the submitted notional. The reported order amount must
still match the command exactly. Accept this one-cent shortfall only
when the complete prefix of trades, individual fills, holdings and posted
cash agree in the transaction that saves the receipt. Roll back to
UNKNOWN on a discrepancy. Reject a larger shortfall or any excess debit.
Apply the actual debit to subsequent cash checks and replay. Keep the
original order limits and dollar reserves unchanged. The cent cannot
increase a subsequent purchase in the same group. An unresolved cent
requires same-day account evidence. If the session date has changed,
keep it UNKNOWN for review. Older funding formats retain their rules.

Continuation subtracts the larger of the actual gross cost and posted debit,
then floors the remaining gross budget to cents. For a repeating average fill
price, also prove that rounding the exact activity cost **up** to cents
matches rounding the reported quantity times average **up** to cents. If the
two imply different unspent budgets, require review before continuing.

## Dispatch, verification and recovery

For an approved group, check the remaining window, lock and authorization
before recording funds. Respect the [current account limits](rebuild-fractional-power.md)
at preflight and again at each purchase. Include preceding actual debits
and headroom in the remaining group limit. A lookup may recover an existing
command even if a later purchase would now be unaffordable. A missing or
ambiguous order outcome still requires lookup by its original ID.

Use the same filtered sequence for issuer checks on positions, attempted
orders, statement verification, manual review, backup and restore. Keep
the complete signed issuer roster and original IDs. A valid funding
receipt with no funded buys can prove a completed decision after matching
activity, positions and cash. Report only actual fills. The offline report
compares gross allocations, funded dollars and actual holdings separately.
Only unattempted orders that were actually affordable need a statement
exception after preflight. Before funding, treat every outstanding order
as unattempted. Preserve the original record on each restart.

The preview builder must supply a verified gross allocation before the
new policy can run. Historical exact-dollar and `posted-sales-v1` records
retain their original meaning.
