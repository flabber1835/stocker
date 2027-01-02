# Disarmed Roth restart and package qualification

Extend the [checkpoint drill](aegis-roth-checkpoint.md) and
[5.19 packaging rules](aegis-roth-epoch-package.md) with offline checks.
Use only disposable databases, a synthetic peer and in-memory witnesses.
Keep every installed package and all task definitions unchanged.

## Lost reply before the next checkpoint

A worker can die after committing possible delivery and before the
independent witness advances. Keep the previous checkpoint intact. Show
that a fresh restore at that still-current pin can report an earlier
ready order while remaining fenced against sending. Compare the original
journal after reconnecting to the same database with that restore.
Require an exact match to the witness before accepting reentry. A
disagreement must stop before requesting new observations. Look up the
uncertain order only by its original identity, preserve its incident and
verify that a successor checkpoint cannot erase the attempt. This covers
a worker interruption with the primary journal intact. Losing both the
primary and evidence of possible delivery requires separate review.

## Loss of the original account journal

Add a separate, read-only comparison for the paired daily simulator. Test
an independently saved checkpoint of the claimed stage, taken before the
first attempt. Its ordered instructions identify the possible orders even
when that checkpoint still shows them as ready. A fresh restore stays
fenced. Use the existing checkpoint chain. Publishing a lower-bound attempt
time as an ordinary checkpoint before recording the actual handoff can
prevent a later checkpoint from proving time continuity. Do not change
either timestamp rule.

Only the latest independently expected archive, exact market, original
binding and matching fenced image can enter the comparison. Derive the
plan and ordered requests from that image. Admit a filled prefix and
remaining untouched requests, optionally with one leading possible send
without a reply. Refuse conflicting, retired, canceled, partially observed
or already confirmed requests. Keep all earlier claims and confirmations.
Recheck the archive, pin, fence and journal around the observation.

After the placement cutoff, require both fresh simulated order histories,
the overlapping prior session, a clear transfer check, zero open orders,
all component fills and statement debits. Only a contiguous sequence of
additional completed orders in the current stage can be a candidate.
Require explicit account and order identities, creation and submission
times inside the original placement window and no earlier than the
available lower bound. Include the quiet minute and refuse a sale if
even its earliest possible handoff would miss the remaining rotation
budget. A durable stop precludes further ready instructions. A leading
possible send can only explain its own missing response. Neither a claim
nor a broker timestamp proves an actual handoff. Respect exact fill time
ordering, the daily fee calculation and the original quantity or
notional. Check hypothetical cash, buying
power, accrued fees and all holdings. Only the total accrual is
independently compared. Individual fee increments are hypothetical.
This cannot prove actual handoff time, pacing or spending permission.
Keep the two-second read budget.

Report only a held finding with the number of additional matching orders.
Zero or inconclusive evidence is always held. An absent order never proves
it was unsent. Never write a receipt, infer a canceled order, promote the
copy, lift a stop, authorize a replacement, or ask a sender to do anything.
The exercise cannot establish exclusive control, off-host durability or
the absence of a later unarchived claim. It does not install an automatic
pre-stage checkpoint or grant any authority to trade.

## Isolated module qualification

Specify the complete set of Roth Python modules for an offline rehearsal
independently of the installed 5.19 payload. Test import and lazy dependencies
from a temporary tree with the checkout's Roth package excluded. Use the
reviewed batch runtime for shared support. A changed dependency requires
explicit review of the list. Never search for missing modules in the
installed package or copy a reader, launcher or credentials into the set.
Keep the live transport disabled. In the isolated interpreter require
the synthetic formation to pass with clear funds and hold on a pending
transfer. Verify the historical 5.19 list no
longer suffices for the newer sources without altering the original release.
This is a build check only. It cannot qualify an installed writer, a complete
host runtime or an account backup.

## Two shadow lots for one listing

Use the existing PAPER ownership calculation as a separate reference
for which lot survives. Start with a synthetic projection containing
two lots on one listing. Exit only the smaller lot, require one net
fractional sale, account for the cent-rounded receipt and retain the
remainder through a subsequent idle session. Reject quantity drift of
one nanoshare. Check that a conflicting issuer or missing inventory
cannot produce a plan. The Roth order plan works at listing level,
so equal aggregate quantities cannot authenticate a slot number. The
sealed upstream projection still has to prove that identity. This
fixture assumes the conversion already happened and settlement completed
overnight. It supplies no real account evidence or change to sizing.
