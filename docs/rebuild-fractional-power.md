# Posted buying power for fractional PAPER purchases

## Before committing to a sale

For mixed fractional openings check posted cash, prior equity, the 1×
multiplier and the $1 cash to buying power tolerance during the observed
preview, again during approval and on the existing account read before
each new sale. Require an exact cash match on the first sale against the
approved cash or, on restart, the reconciled balance after completed sales.
During an uninterrupted sale sequence the latest receipt may still be
posting. Check eligibility and the cash to buying power tolerance before
each subsequent sale. Reconcile posted cash exactly again before funding
any purchase. An eligibility change stops the next sale before its intent.
Require explicit clearance of the user suspension flag on
RC1 opening accounts alongside the account and trading flags. Missing
or malformed evidence blocks the opening. A sales-only reduction has
no purchase funding requirement.

This check establishes account eligibility only. It gives no authority
to spend. Keep the post-sale group and per-purchase checks below.
Reconcile an existing command by its original ID before checking any
new sale. Never repeat a sale to recover a missed purchase.

## After sales

The [fractional funding calculation](rebuild-posted-sales.md) needs a
fresh spending limit after sales. Read the bound Alpaca PAPER account,
require the approved prior equity and reconcile posted cash exactly with
the journal. Require an active USD account with both blocking flags clear,
a multiplier of one and nonnegative cash and buying power. A difference
greater than $1 between the two balances blocks the purchase. Return the
observed buying power separately so the allocator can use the lesser
balance. Estimated sale proceeds and pending credits confer no authority.
Unexplained movements still block under the existing evidence rules.

For each new fractional order, repeat that account check in the existing
preflight. Require a whole-cent principal of at least $1. The principal
plus $1 of headroom must fit within each of posted cash, current buying
power and any remaining conservative group limit. This also applies to
increases of existing positions and the Treasury sleeve. A failed check
creates no intent and authorizes no fallback order.

This step adds an opt-in check only. Existing approvals retain their
original terms. A recorded intent always takes the existing lookup path
first, even if the current account could no longer fund that order.
Activation, handling unposted debits and the special late Treasury
purchase require separate work.
