# Posted buying power for fractional PAPER purchases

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
