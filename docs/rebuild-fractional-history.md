# Reconstructing fractional purchase history

Only a complete, verified PAPER opening or an explicitly reviewed
exception can establish a remaining purchase budget. The caller first
proves the approval, [funding record](rebuild-fractional-posting.md),
receipt sequence, actual fills, balances and any unattempted purchases
in the same journal snapshot. An empty query cannot establish that an
order was skipped. An unresolved order blocks this process.

For `fractional-posted-v2`, read gross purchase budgets from the approved
plan and the corresponding buy receipts from that exact opening. Include
any explicit `fractional_residuals` with value `"0"`. A residual explains a
missing position and never represents a broker order. A continuing
target rounded to zero can have a full sale and a zero residual in
the same approval. A sale that retains shares cannot explain that
combination. Keep issuer exclusions separate. Historical exact and
`posted-sales-v1` approvals retain their original rules.

Apply the [remaining budget calculation](rebuild-fractional-continuation.md)
to each admitted purchase, including confirmed skips. Use exact rational
multiplication of reported shares and average fill price for historical
receipts. Before relying on this product, reconciliation must establish
that the sum of actual executions and this product agree both when
rounded to the nearest cent and when rounded **up** to cents. The first
test protects statement cash. The second protects the remaining budget,
which rounds down after deducting cost. An ambiguous average requires
review even if the posted cash matches.

Bind any remainder to its approval ID, exposure and ownership map.
Preserve zero amounts for missing positions. If the map has no remaining
budgets, there is no evidence to carry. At the next decision verify that
the evidence matches the proven predecessor, compare each episode and
translate the surviving ticker amounts to permanent security IDs including
BIL. Recovery must check every intervening decision. This operation
cannot create claims, submit orders, change the prior approval or grant
permission to trade.
