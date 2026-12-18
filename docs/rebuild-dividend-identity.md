# Distinguishing payments in reviewed historical replay

This is an additional check for the offline paired study. Keep the
[original formation reader](rebuild-grouped-dividends.md), sealed
receipts, daily processing, account reviews and broker cash unchanged.
Rebuild the entire study under the new rule. Never carry forward an
earlier simulated credit that would now be disputed.

## Two versions of a possible payment

A provider row ID identifies an observation. Different observations may
describe the same entitlement at different precision. For one security,
ex-date and payable date, compare the closed rounding intervals of all
cash amounts. Center each interval on the exact decimal rate and use
half a unit of its reported last place on each side. Cap the unit at one
dollar for a whole number. Use exact fractions and retain trailing zeros.
If any two intervals touch or overlap, refuse the group. A fee, flag,
source ID or rounding difference cannot resolve it. Never round an amount
to make it match, drop one row or pay both. A later source correction
requires separate evidence and a new run.

Reject the same ambiguity when projecting one reference rate and before
constructing the reviewed opening for any held or queued security. Include
sales and aggregate by security across lots. Preserve original checks for
all terms, identity, economic dates, unsupported combinations, prices and
proper subsets. Different payable dates can represent distinct installments.
Passing this test alone establishes neither gross USD terms nor entitlement.
