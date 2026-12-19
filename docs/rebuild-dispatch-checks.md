# RC1 account and cash checks before dispatch

Keep the shared account model and final equity check beside the other
order checks. The reconciliation reader imports this contract. Basic
purchase and sale modules must be usable without loading the market feed.

For the [supervised opening](rebuild-paper-check.md), require both account
reads in each observation to agree on the bound USD account, ACTIVE status,
both blocking flags clear, prior equity and posted cash. Use the same strict
account schema on the existing per-order read for every new sale and
purchase, including BIL and increases. Compare prior equity on this read
to the exact approved value. A refusal precedes the intent,
submission claim and broker request. These reads cannot make broker state
atomic.

Start the purchase budget at the cash in the approved proposal. Credit
only reconciled sales from that approval and debit each preceding
reconciled purchase at its gross fill value rounded half even to cents.
Require the remaining exact purchases to fit this budget before starting
them. The account read for each new buy must match the expected balance,
even if the first buy has no preceding sale. Keep the independent
conservative spending limit from earlier buys. A later credit, debit or
stale balance stops dispatch. For example, $90 approved cannot pay for a
$100 order even if the next account read shows $110.

Reconstruct the balance before each exact purchase in approved order
when resuming, verifying an opening or checking a backup. Require each
saved `cash_before` to equal that balance, including for an incomplete
prefix. Start the conservative spending limit at the approved balance
after confirmed sales. For each attempted fixed purchase, require the
posted cash to cover that order and all following approved purchases,
even if the following purchases were never attempted. Compare only the
current order to the conservative limit, as at dispatch.
Debit the larger of the notional and unrounded
gross purchase cost. For example, a $100 purchase filled at $100.004
against $200 leaves $100 posted but only $99.996 available to spend.
A mismatched receipt cannot supply the extra fraction of a cent. Keep
the original UNKNOWN lookup available for an exact purchase. Finding
the order does not validate a conflicting balance or permit another leg.

Only [posted-sales-v1](rebuild-posted-sales.md) may scale purchases.
Older exact approvals keep their original dollars. Reuse saved results
and look up an UNKNOWN order by its original ID without requiring trading
permission or current spendable cash. Preserve prior approvals, receipts,
claims, and the existing checks for non-RC1 plans.

Apply the same spending limit to attempted purchases under
`posted-sales-v1` using each scaled notional. Two $200 maxima funded
by $200 of sale proceeds allow $100 each. If the first fill costs
$100.004, reject a second $100 intent during reconciliation and backup
even when its saved balance matches the $100 posted. Keep the original
terms checks for an UNKNOWN lookup. A lookup alone cannot establish
that the order fit the budget.
