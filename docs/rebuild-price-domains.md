# Validate economic dates and the opening price basis

Validate action dates at the common RC1 capture boundary on download
and on replay. Require an ISO ex-date on both split directions and
cash dividends. A separate effective date must agree. Process dates
remain provider retrieval metadata. An unresolved event must never
reach history screening or quietly disappear from the warm-up.

Compare the open's split-adjusted to raw price factor with the close's
factor, independently for each security and session. Allow at most
0.1% relative discrepancy for rounded prices. The December rehearsal's
maximum observed discrepancy was below 0.092%. This general check does
not relax the stricter existing checks on split continuity. Apply it to
the actual historical opens used in book formation and to new and
stored daily observations before any simulated opening.
