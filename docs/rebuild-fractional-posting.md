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

This increment implements the receipt and replay rules. It has no order
transport. Activation needs the approval, execution and recovery changes.
Historical exact-dollar and `posted-sales-v1` records retain their original
meaning.
