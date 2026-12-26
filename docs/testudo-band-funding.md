# Testudo rebalance funding

Keep the [offline proposal](rebuild-testudo-execution.md) unchanged. When
preparing a single execution approval for an existing Testudo book, bind
the original trims, the deficit weights and the possible purchases together.
All symbols must already be held. No entries, exits, bills or carry may
participate. Each deficit's share of prior account equity, rounded down to
cents, sets its maximum gross purchase. Omit zero ceilings. This bounds even
an unexpectedly large sale. Keep permanent security ID order and the same
order identities across interruptions.
Reject a band at preview compilation if its fractional posted-cash funding
policy is missing or changed. A different policy could spend existing cash.

Only after the last trim, match the entire sales prefix against broker cash,
positions and fill activities. Stop on any difference. At funding subtract
the original cash from the smaller of posted cash and unlevered buying
power, floor at zero and cap at prior equity. Split that amount by the
original deficit weights and use the usual fractional allocator and its
one dollar of headroom per purchase. Old cash stays in the account. Bind
the sale receipts, original approval, balances and purchase amounts to the
existing single funding receipt. Reproduce that receipt on restart without
repricing. Verify any purchase receipts as usual. Unused ceilings and small
remainders expire with this opening and never become future purchases.

This path preserves the existing approval checks and order journal. It
does not activate a timer, grant trading authority or modify Rebuild.
