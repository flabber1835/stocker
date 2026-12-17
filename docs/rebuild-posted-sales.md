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
