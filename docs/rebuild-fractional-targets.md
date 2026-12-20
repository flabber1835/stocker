# Translate fractional targets into proposed PAPER orders

The execution layer translates a single verified
[allocation](rebuild-fractional-sizing.md) into the dated broker symbols
and asset IDs for review. This calculation has no broker or journal access.
The caller proves the closing publication, share units, permanent IDs,
broker assets, account history and any [carried budgets](rebuild-fractional-continuation.md).
Use exactly one verified close for all securities, including inherited exits
and the Treasury sleeve. Require the target opening to be the following
exchange session.

Use only the verified long balances. A new cash formation must match its
starting capital. Only a confirmed migration may have other holdings and
those holdings require the reviewed inventory. At unchanged exposure a
missing position needs an explained omission or carried budget. A verified
never-funded exit has no shares to sell. A new allocation cancels previous
purchase budgets and reconsiders eligible holdings.

Keep the complete [ownership map](rebuild-fractional-continuation.md).
List each sale first in broker symbol order, with the exact starting,
sold and retained quantities. List positive gross purchases in the
allocator's order and bind new entries to their original slots. Positive
amounts below the purchase minimum remain visible to the
[funding decision](rebuild-fractional-posting.md). Record explicit zero
budgets and eligible empty positions with no positive allocation as
`fractional_residuals` keyed by broker symbol. An issuer omission stays
separate. No zero budget creates an order.

The caller still applies issuer admission. Keep slot priorities only for
admitted purchases and attach `fractional-posted-v2` only when at least
one purchase remains. These proposed amounts grant no authority to trade.
