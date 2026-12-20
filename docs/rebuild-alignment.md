# Measure RC1 PAPER alignment

This is an offline diagnostic for the [trading-day recovery check](rebuild-trading-day.md#recovery-qualification).
It never proposes or approves orders. It has no broker binding, no scheduler
and no write path. Strategy, planning, verification and recovery must never
depend on it. An issuer exclusion is an intentional constraint and a dollar
difference can reflect fill prices. Neither authorizes trading.

From `rebuild/`, supply the separate private STOCKER_PAPER_DSN and
STOCKER_PLANNING_DSN and run one of the following commands. Keep output
private. The existing operations page without the flag still needs only
the PAPER journal.

```sh
python -B -m stocker_batch.rc1_alignment FIRST_OPENING LAST_OPENING
python -B -m stocker_batch.rc1_operations LAST_OPENING --alignment-from FIRST_OPENING
```

Use inclusive exchange dates in YYYY-MM-DD format. Read both journals in
separate repeatable read, read-only transactions. For each session require
the dedicated account, exact reviewed approval and prior closing publication,
same shadow account and BIL identity, matching request, digest and opening
date. A `prior-close-v1` approval records prices used to size the orders.
Match its session and capture to the closing publication. Never use these
prices to measure the opening. Only historical approvals without a valuation
tag can supply frozen opening marks for a resize, recovery or reduction.
For those marks the report verifies the recorded scope and digest and
cannot verify their source or capture time.

For tagged approvals and any other opening without approved opening marks,
require the matching dated offline rehearsal. Supply the private
STOCKER_RC1_DIRECTORY capture root for this check. Read the original daily
receipt and reproduce every opening quote, including BIL, from the capture
bound to the rehearsal input digest. Refuse missing files, a changed
positive price or a changed scope. The report can be slower over many days
because it verifies original files. Never mix quotes across sessions or
use today's marks for missing history. Report a digest
of the comparison inputs. Never print native account or order identifiers.
This measures the verified opening as recorded, with no inference about
the current account. Until ordinary opening marks are available after the
evening rehearsal, mark that date unavailable.

* **Intended** starts with the approved account terms before company
  exclusions and funding limits. Include original withheld buys. Retain
  confirmed sale targets exactly. Express dollar buys as equivalent
  shares at the reference open for attribution only.
* **Permitted** applies the recorded company exclusions and existing
  posted-sales rule to those terms. A reviewed unattempted leg still
  belongs to the approved comparison. If a reviewed sale failed to fill
  completely, show zero additional permitted buys for that opening.
  An unexplained funding discrepancy makes the comparison incomplete.
* **Achieved** reconstructs only a verified opening from its starting
  statement, validated order receipts and reviewed cash links. A quiet
  day still needs its original receipt. Keep unresolved, missing, damaged,
  stale and unattempted evidence distinct. Never assume an UNKNOWN filled
  or failed. This report cannot independently confirm broker activity.

Carry both reference quantities and remaining reference cash for continuing
assets across contiguous unchanged allocations. A price move changes the
marked value without creating any cash movement. Apply changes in reference
units at the next common mark. A reset to a new allocation uses the actual
opening equity for sizing and leaves the separate wealth history intact.
Match asset IDs and confirmed starting holdings.
A resize starts new reference quantities. A new sale sets its exact retain
target. A withheld holding leaves the comparison at a proven exit.
At unchanged exposure, a rejected or omitted purchase may leave
reference shares even though the account never held the stock. Use
the approved shadow book and its ticker mapping to identify an exit
at this opening, including during repair. For a name with no actual
position and no new leg, mark both reference views through that open
and move their remaining value to reference cash. Preserve the accrued
wealth difference. A missing required mark leaves the session unknown.
Absence from the next account or quote list alone cannot prove an exit.
This comparison creates no order, receipt or real cash movement.
An incomplete interval breaks continuity. If a later reportable day
restarts from the opening balance, label the new basis and suppress the
full-range wealth gap. An unpriced omission stays
unknown until its basis is available. Start at or before the incident,
ideally the first approved opening. A range starting later can only
measure against its opening balances.

Value stocks, BIL and posted cash separately. Show the controller mandate
alongside actual stock exposure. Core can contain idle cash. Use each
view's own total for percentages. Show achieved minus intended value in
dollars and weight in percentage points. Preserve sub-cent differences in
the data and use a one-cent absolute reporting threshold per row, including
cash. Count consecutive exchange openings with any gap at least that size.
Round displayed dollar arithmetic to 18 decimal places, sufficient for
products of two nine-place quantities. Keep exact Decimal comparisons
within the range before formatting. For a closing reviewed exception,
identify unattempted, proven unsent or terminal order symbols separately.
Time to alignment is the number of sessions from the first observed gap to
the first comparable aligned opening. A missing session never proves closure.

For a comparable run, track the marked wealth difference against carrying
the intended account and executing its frozen changes at the reference
opens. Start from the same cash and holdings. Include execution prices and
cash rounding. For an opening cash review require the previous approved
balance, include its change once in the reference cash, and suppress
wealth attribution for the rest of the interval. Never attribute
unexplained external flows, reviewed cash
changes or an unfunded hypothetical portfolio to strategy returns. Show
wealth as unknown in those cases. A closed position gap need not recover a
past loss. No alternative planner, backtest or performance claim is implied.
Incomplete coverage returns a nonzero status independently of the measured
size of any economic difference.

## Supervised recovery and reductions

An opening with `recover_from` must reprove its saved predecessor using the
dedicated journal in this snapshot. Require the recorded resize decision.
The strategy's prior exposure alone cannot tell whether a missed transition
actually ran. Price every required name at the same opening. A position
inherited during recovery or migration beyond the current panel must be in
the proven opening balances and have a matching full exit for its exact
shares and asset. For a tagged approval, price that exit from the same
verified daily capture only if its dated eligible listing matches both the
asset UUID and ticker and the raw opening bar has traded volume. For every
tagged comparison, recheck the opening date's stock identities and mark the
report incomplete if a split or stock dividend could change the share
units of a starting position. Keep the
rehearsal's own quote scope exact. Missing or conflicting evidence makes
the comparison incomplete. An interval skipped before recovery leaves the wealth
gap unknown even when the requested range begins on the recovery day.
A skipped opening cannot start or close a measured gap.

For consecutive verified openings, value the previous difference in
shares up to the new opening before resetting the comparison. Reset
reference shares and cash on a recorded resize or a change from the last
approved exposure. A reversal after a verified zero fill can leave actual
positions untouched while the comparison must retire the prior allocation.
Preserve any measured wealth difference through this change.

Recheck the immediately preceding verified opening against the signed
account basis for a supervised reduction, even if the range starts on
that reduction. Restore the original deferred dollar amounts to the
intended view. They remain absent from the permitted view. Require
the exact symbol, asset and starting shares for each such amount. A deferred
buy without a known budget makes intent unmeasurable. Do not derive one
from remaining cash. For an ordinary reduction with no frozen quotes the
matching rehearsal still supplies all marks. Label the reduction or
recovery date on each summary row once its opening evidence is verified,
including when missing marks or a missing budget prevent valuation.
