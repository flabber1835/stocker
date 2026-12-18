# RC1 account and cash checks before dispatch

For the [supervised opening](rebuild-paper-check.md), require both account
reads in each observation to agree on the bound USD account, ACTIVE status,
both blocking flags clear, prior equity and posted cash. Use the same strict
account schema on the existing per-order read for every new sale and
purchase, including BIL and increases. A refusal precedes the intent,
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

Only [posted-sales-v1](rebuild-posted-sales.md) may scale purchases.
Older exact approvals keep their original dollars. Reuse saved results
and look up an UNKNOWN order by its original ID without requiring trading
permission or current spendable cash. Preserve prior approvals, receipts,
claims, and the existing checks for non-RC1 plans.
