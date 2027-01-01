# 5.74 · A simulated return from BIL with lower verified proceeds

## Decision

Test an opt-in `stock_return="proportional-v1"` on the compound
[simulated daily fee protocol](aegis-roth-daily-fees.md) only. Keep the
order connection fully disarmed. This experiment changes neither an
installed service nor real trading policy. It requires explicit permission
to reuse proceeds in the simulation. Preserve existing behavior and bytes
when the option is absent.

Apply the rule only when exposure rises from zero or 55% to 55% or 100%,
the only sale is BIL and every purchase is a stock. For 100% require a full
BIL exit. For 55% require retained BIL. Keep the same Wealth Core names,
approved quantities to sell, decision marks, gross ceilings and capital
limits. A formation, a flat target, a stock sale or a mixed purchase group
cannot use this rule. The defensive BIL rule remains separate.
Check eligibility, current funds, the complete original decision and
reserve at the prior marks before any sale. Check permission again at
handoff. A forecast of proceeds cannot fund an order.

## From sale to purchases

Confirm the full sale and reconcile shares, gross, charged fees, cash,
buying power, commitments and holdings before deriving a group. Preserve
the existing hold on any uncertainty, pending transfer, unresolved order,
ineligible proceeds or unexplained balance difference. The tested
shortfall is an explained fill-price or fee effect only. No fixed cash
buffer or emergency order path is introduced.

1. Limit the gross basket by the original budgets and by the lesser of
   posted cash, buying power and eligible funds after commitments, less
   the original rounding reserve of half the order count rounded down in
   cents. Keep the original one dollar allowance on each purchase.
2. Recheck the exposure limits on the smaller of sealed and updated
   capital, using exact retained quantities at the approved close. Cap
   new equity purchases at the remaining equity allowance rounded down
   to cents. If an unchanged holding already exceeds a limit, hold for
   review. Never issue an extra sale to make this adjustment fit.
3. Distribute available principal in proportion to the original purchase
   principals using integer cents. Assign residual cents by largest
   remainder with stable plan order breaking ties. No purchase can grow.
   Require every original name, at least one dollar of principal per name
   and the entire original reserve. A minimum violation holds the whole
   purchase group. Do not drop a stock, borrow, or redistribute a second
   time. Leave excess cash in place on a favorable sale.
4. Freeze the derived group once. Include the policy, net proceeds and
   actual principal in the request identity. The original broker client
   ID still identifies the account, opening, side and security. Recompute
   the same group from the sealed plan and original confirmed sale on
   each read, retry, pinned checkpoint and independent restore. The
   remaining budget checks count purchases and fees already posted.
   A lost response requires lookup and keeps the original durable stop.
5. For both directions of a daily rotation, revalidate the purchase
   stage against every original sale receipt on each execution read.
   Match the asset, broker ID, exact quantity, gross, fee and timestamp
   separately, even when different evidence gives the same net. Rebuild
   the sale confirmation from the original positions and sale receipts.
   Match both ordered request lists and issue times to the sealed sale
   and purchase groups. Verify the complete intervening sequence of
   original sale receipts against the recorded outcomes.
   Withhold dispatch, lookup and capture on missing or conflicting proof.
   A net amount alone cannot establish a confirmed sale.

Qualify exact-cent conservation, label and quantity changes, one-cent
and severe shortfalls, favorable execution, approval and posted-balance
failures, restart, ambiguous delivery and independent recovery. Include
the regression module in required CI. Keep changes in the offline
execution boundary, outside every installed archive and session reader.
