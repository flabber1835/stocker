# Funding RC1 PAPER buys after confirmed sales

For new RC1 execution previews containing both sales and buys, bind the
literal funding rule `posted-sales-v1` in the proposal and its approval
digest. Display that rule with the preview. Its listed dollars are maxima.
Existing proposals without the rule retain exact dollars, including for
lookup, statement review and restore. Never reinterpret an old approval
as authority to change a submitted amount. When a pre-upgrade mixed
approval is still pending, the current preview includes the rule and has a
different digest. Its fresh check blocks further submissions against that
old approval. Reconcile existing orders by their original IDs and review
any unattempted suffix under the previous statement rules. Do not edit
the approval or reuse it for another session. The planning book, controller,
asset identities, retained shares and execution order do not change.

Complete every sale first. Compute the budget from the approved starting
cash plus each reconciled sale's gross proceeds rounded to cents, half
even, as in statement verification. Before each new purchase require
that the posted account cash agrees with this budget less earlier
purchases. Never count projected sale proceeds or a new deposit. Keep
the existing conservative limit from preceding buys. If the budget falls
short, multiply each approved maximum by the same ratio of whole available
cents to total requested cents and floor each result to cents. Keep the
remainder as cash. Never increase a purchase. If a scaled amount becomes
zero, stop before any buy and require supervised resolution. A broker
refusal, missing evidence, incomplete sale or unexpected cash still stops
the batch. Do not replace an order or infer its failure.

For example, selling 16 shares at $99.99 with $400 of starting cash
funds a maximum $2,000 BIL leg at $1,999.84. Require the account to
show $1,999.84. Save the maximum, actual notional and observed cash
under the original client ID before sending. Use the original terms
on recovery, even if the account has since changed. Verify them from the
approved proposal and original fills when checking any attempted purchase,
including an interrupted or proven unsent one, in reconciliation, the
following opening and local backup verification. Leave an unattempted
suffix unfilled. Review it through the existing [statement process](rebuild-reviewed-resolution.md).
No recovery or backup grants trading permission.

## Offline qualification of fractional PAPER funding

Qualify the current PAPER rule separately from the active proposal formats.
Use the opening intent order and purchase arithmetic from `1b965da16d7e`
in `sentinel/execution/executor.py` and `fractional_progress.py`. The
inputs are already admitted fractional purchases, each with its remaining
gross dollar budget after earlier confirmed fills and reserves. Entries
go first in zero-based slot order, then other increases by stable security
ID. Keep the original budget for each ID. Surplus cash stays unallocated.

Start a group with the lesser of posted cash less reserved debits and
buying power, floored at zero. For each purchase reserve $1 of headroom
inside both its budget and the remaining cash limit. Round affordable
principal down to cents and require at least $1. Subtract principal and
headroom once from the group limit. An allocation below $2 stays in cash.
If cash is insufficient, defer the purchase. Distinguish the case where
a pending credit would take the original group limit across the minimum,
without counting that credit as cash.

Report any budget still large enough for a further purchase assuming an
exact full fill. This is a forecast only. Actual continuation requires
reconciled fills, a fresh cash check and the original allocation bound.
This calculation grants no submission authority. Whole-share fallback
and the special end-of-window defensive sweep are outside its scope.
Existing approvals, `posted-sales-v1` and recovery stay unchanged.
