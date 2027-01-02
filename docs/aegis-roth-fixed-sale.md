# 5.76 · Keep the approved BIL sale on a partial return to stocks

## Decision

Use a new opt-in `stock_return="fixed-sale-v1"` for the disarmed daily
compound simulator. The previous [proportional return](aegis-roth-stock-return.md)
keeps its original behavior. Carry the chosen mode through the existing
binding, plan hash, purchase intents and recovery comparisons. Never
reinterpret historical records or enable a new mode on an existing
ledger. Wealth Core, the controller, live policy, service
installation, broker access and trading authority stay unchanged.

The partial return from zero stock exposure to 55% can leave more than
45% in BIL at the decision marks after expenses or a lower sale price.
In a $125,000 fixture the planned sale of 687.490045 shares at $100
left 562.499955 BIL shares. After costs the latter exceeded the revised
45% ceiling by about $0.65. Increasing the original sale by 0.315936820
shares covered a $99.90 fill in the exercise but still stopped at $99.89.
Keep the exact approved sale and allow drift in the retained BIL weight.
At a $95 sale in that fixture the retained weight reached 46.27%. The
fixture uses decision marks for the remaining shares.

## Limits

1. For the partial branch require only BIL in the opening holdings, an
   exact positive BIL sale with a positive retained quantity, and only
   stock purchases. Require a confirmed previous zero exposure. Full
   returns to 100% keep the prior sizing checks, including a complete
   BIL exit. Keep stock sales, BIL purchases and initial funding separate.
2. Check both target sleeves and the full original group including
   reserves at the decision close before selling. Hold on any unverified
   proceeds eligibility, commitment, transfer or unexplained discrepancy.
   Confirm the original broker, sale quantity, gross, fees, timestamps,
   net cash, power, retained inventory and permission before purchases.
3. Keep the 45% retained-share check against the original decision
   capital. Recompute total capital at the same marks using actual net
   sale proceeds, capped at the original capital. Cap the stock group
   including headroom at 55% of that revised value, rounded down to
   cents. Require the whole portfolio to fit the revised value. Charge
   no fee twice. Never raise a stock ceiling, add a stock, sell more BIL
   or use a projected or unexplained credit. Preserve each minimum,
   dollar headroom, rounding reserve and proportional cent allocation.
4. Reapply the rule at delivery and recovery using the same sealed mode.
   Preserve an unchanged day without forcing a sale merely to restore
   a drifted fraction. A later change uses freshly reconciled positions
   and its own decision marks. If the stock names change at the same 55%
   target and retained BIL still exceeds 45%, the ordinary exposure
   check holds that replacement before any sale. Never carry a stale permission.

## Qualification

Use disposable PostgreSQL and in-memory orders only. Exercise lower,
unchanged and higher sale prices, transfers, withheld permission, changed
receipts, mismatched modes, exact recovery and the next session. Test both
the revised stock cap and the original BIL ceiling independently. Preserve
existing strict-mode and full-return regressions and include new tests in
offline CI.
