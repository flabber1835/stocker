# Compounding in the held Roth exercise

The [continuous mandate](aegis-roth-continuous.md) has an explicit
compounding option. The existing fixed-dollar exercise keeps its original
calculation and serialized representation. Neither option authorizes live
orders.

## Initial allocation and later openings

The initial amount in a compounding mandate must exactly match verified
cash, settled funds and buying power. Require zero commitments, no starting
positions and a purchase-only formation. Bind the account, first session
and permission to reuse posted proceeds for the life of the mandate.

On each later opening, multiply every reconciled starting quantity by its
sealed raw close, including BIL and positions slated for exit. Add cash
and subtract known commitments once. Size at this exact value. Store the
smallest whole-cent ceiling that covers it in the plan's capital field.
Rounding up prevents a fractional cent on an existing holding from
triggering a sale or blocking a cashless continuation. It cannot create
spending power. The allocator uses exact starting quantities and actual
unreserved cash. The guard separately checks exposure and available funds.
Preserve the original plan through the sale and purchase stages.

Include commitments in the plan fingerprint and match them to the fresh
evidence. Recompute the capital ceiling from the immutable plan at binding
checks and on journal recovery. A plan alone cannot prove those marks came
from the approved generation. The projection, lineage and inventory checks
remain mandatory.

## Cash continuity

Keep continuing quantities unchanged while the controller's target is
unchanged, apart from model exits. Posted dividends enter the reconciled
cash balance and participate in the next ordinary sizing decision. A
dividend alone never causes a purchase. Use the existing journal's
terminal receipts and independently reviewed activities to prove the
change in cash and holdings when claiming a subsequent opening. A computed
capital figure alone cannot admit a transfer. An unmatched deposit or
withdrawal blocks the claim, even if the plan and observed cash agree.
External flows require a stop and a separate owner-reviewed capital
decision. This exercise has no automatic transfer admission or restart.

The [income evidence exercise](aegis-roth-income.md) supersedes the
synthetic compound journal's use of generic recovery adjustments.
Keep unmatched cash on hold until the source is independently proved.
