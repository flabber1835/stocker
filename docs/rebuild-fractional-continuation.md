# Remaining fractional purchase budgets

The execution layer can carry an unfinished gross purchase budget from
one verified PAPER opening to the next. This offline calculation supports
the proposed `fractional-posted-v2` policy. It grants no order authority,
changes no existing approval and has no effect on the simulator, Wealth
Core or Sentinel.

## Reconcile dollars

Use the original approved gross budget for each admitted purchase, in
whole cents. The caller must establish one verified outcome for every
budget. Supply either its original buy receipt or explicit proof that
funding or a reviewed decision skipped it. An absent receipt by itself
proves nothing. Never create an order or claim to represent a skip.
Unknown or unsettled outcomes block continuation. A terminal exception
or unsent receipt requires the existing independent review.

For each positive fill, match all native executions with that command.
Supply their exact combined gross cost. The caller must prove the cash
debit equals this cost rounded to cents under the existing statement
rules. A rounded average alone can lose enough information to change the
next budget. Deduct the larger of the exact gross and the posted debit,
plus the [one dollar reserve](rebuild-posted-sales.md) once per filled
command. Round the remaining budget down to cents. A skipped or proven
zero-fill order consumes neither cash nor reserve.

For example, a $30 gross allocation clipped to a $10 fill carries $19.
If the following opening cannot fund a purchase, $19 remains. A later
$18 fill uses the remaining budget including the reserve. Only a fully
filled command releases a remainder below $2. A skipped $1.99 budget
or the last $1 after a canceled partial fill still reduces the room for
fresh Core entries as long as the same episode continues. Preserve even
an explicit zero to explain a missing position. A budget below $2 can
never authorize a purchase.

## Follow the ownership episode

Bind the ownership map to the verified proposal. Each ticker identifies
its permanent `security_id`, broker `asset_id` and a slot-ordered
`episodes` list. Each episode contains `slot`, `issuer_id` and
`entry_session`. A planned admission starts on its target opening. A
holding of age zero entered on the current close date. Count older ages
in XNYS sessions. Exclude departing lots. BIL has its own pinned asset
and an empty list.

Carry a remainder, including a zero, only for the same exposure and
continuing episodes. Cancel it on exit, a new episode or a resize.
At zero exposure only BIL can carry. At full exposure only Core can
carry. An unexplained change of ticker or broker identity for a continuing
security requires review. Apply these checks at every intervening
decision when recovering from a gap. Recheck the verified parent,
actual holdings, issuer admission and fresh available funds before any
new proposal. No share quantity or price movement creates a budget.
