# Simulated Testudo opening

At initial funding a zero equity target takes precedence even when the
shadow has a pending band adjustment. Allow only the defensive bill
allocation in this case. A positive initial allocation with a simultaneous
band adjustment remains ineligible for the execution rehearsal.

Run a separate cash account beside the [daily shadow](rebuild-testudo-daily.md).
The caller pins the prior snapshot and decision market, the next exchange
session's opening quotes and distribution evidence, and BIL's corresponding
raw prices and dividend. Each simulation consumes a saved account from the
previous opening or starts with uninvested cash. Only the account receives
fills. Nothing here writes a journal, accesses a broker or creates a command.

Use RC1 fractional sizing at the prior raw close and the funding rule with
one dollar of purchase headroom. Resize on initial funding and Sentinel
transitions. Preserve continuing quantities otherwise. Apply exits and
reductions first. Use only posted simulated proceeds and cash to fund buys.
Keep unspent material commitments until exit or resize. Retain a zero-dollar
record for a planned but unowned position when the target rounds to zero
or a new admission has no budget. It preserves continuity without authorizing
a later top-up. An exit drops that record without selling. A higher opening
sale price cannot increase a purchase ceiling. Model ten basis points per
side using the shadow factors. Include purchase costs within the funded
dollars, floor units to nine places and retain dust. Reconcile raw opening
value before and after fills including costs. No later close prices enter
the fill calculation.

At steady positive exposure, use the queued Testudo band on account quantities.
Both the account simulator and the execution preview use the same trim
fractions and pro rata cent budgets. Fund only from net sale proceeds,
respect per-buy headroom and leave residual amounts in cash. The independent
shadow still follows its research assumptions. Before committing the cycle,
rebuild the admitted changes and deferred budgets from the prior book, prior
account and opening quotes. Require the exact quantities and obligations.
Reject a simultaneous band and resize or outstanding budget
until separately qualified. At zero exposure only the shadow rebalances.

Accrue confirmed ordinary cash dividends separately on pre-opening shares.
Require an explicit zero or a supported rate from the caller for each BIL
session. Keep receivables outside spendable funds and marked opening equity.
Never import a shadow claim. Reject unavailable required quotes, ambiguous
ownership, other corporate action types or pending rights. Settlement of
account receivables, partial fills and broker fees require separate evidence.
These are completed-session simulations and cannot authorize an opening.
