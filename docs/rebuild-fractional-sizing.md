# Fractional PAPER purchase budgets

This offline calculation qualifies the sizing step before [posted funding](rebuild-posted-sales.md).
It follows the decision, projection, held targets and fractional allocation in
the existing PAPER implementation at `1b965da16d7e`. It has no broker access,
approval authority or effect on the simulator or existing proposals.

## Inputs and ownership

Use the approved Wealth Core book and its closing NAV, the controller target,
posted cash, reconciled positive share balances and the verified raw prices
at that same close. Use permanent security IDs throughout. The caller binds
the date, asset identities, price evidence and episode continuity. It must
resolve share changes, unknown orders and pending entitlements before passing
these inputs. Exclude unverified dividend amounts and future sale proceeds
from cash.

An exposure change or initial formation starts a new allocation. Otherwise
the caller supplies only the remaining gross budgets of the same continuing
episodes, including a wholly deferred purchase with no shares yet. An
explicit zero carries evidence of an unorderable remainder. Reserve each
amount once, including any remaining BIL purchase. Drop departed or
superseded obligations before calling. A proven never-funded exit may be
passed as omitted so it retires without a sale. Preserve a prior issuer
omission at unchanged exposure with zero shares and no purchase. On a fresh allocation
consider candidates again under the issuer check. A continuing position
missing without evidence of a carry or omission needs review. A stock with
both exiting and continuing lots at unchanged exposure also needs review
because an aggregate account balance cannot identify the departing shares.

## Calculation

1. Value the account as cash plus every held quantity times its close.
   Include holdings marked for sale. Multiply that value by exposure to
   obtain the Core budget. Divide the Core budget by shadow NAV to get
   the scale for quantities and new entries.
2. On a new allocation sum the continuing shadow shares per security, then
   multiply by the scale and round down to nine fractional share places.
   Allocate the complementary fraction of account value to BIL at its own
   close with the same share rounding. Otherwise retain continuing account
   shares and BIL exactly. An exit retains zero. A reduction specifies the
   exact remaining shares. For an increase round the difference in shares
   times its close down to cents.
3. Deduct continuing stock target value and carried budgets from the Core
   budget, floored at zero. By increasing zero-based slot number, allocate
   each new entry the lesser of its scaled intended dollars and remaining
   Core dollars. Deduct the exact allocation before rounding its gross
   purchase down to cents. Never sweep residual cash into BIL. A new entry
   below one cent has no purchase budget. The caller must remember a
   verified zero position separately when carrying that episode forward.
4. During a supervised migration only, identify every inherited position
   outside the shadow holdings explicitly. Where it matches a new entry,
   count its existing value toward the entry, buying only the shortfall or
   reducing to the affordable nine-place share target. Sell other inherited
   positions in full. This extension handles an invested account that the
   ordinary PAPER entry rule rejects.

The result separates sale retain targets from gross purchase budgets.
Apply sales first. New entries have purchase priority in slot order, then
other increases in permanent ID order. For ordering, BIL retains its
historical ID `SENTINEL:BIL`. Keep the same order through issuer admission
and funding. An excluded purchase cannot enlarge another budget. The
funding step separately reserves headroom, enforces the order minimum
and limits spending to available posted funds.
