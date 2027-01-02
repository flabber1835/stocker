# 5.75 · Prove the next simulated Roth order from two complete account reads

## Decision

Use a distinct `paired_daily="net-accrual-v1"` binding for the
[offline daily protocol](aegis-roth-daily-fees.md). It can run only in
the disposable compound exercise on the in-memory order connection.
Preserve old bindings, archived bytes, readers and the trading hold.
No broker access, production package, permission or LIVE instruction
follows. The choice models amounts that have already reduced cash and
buying power intraday. It does not establish the actual account's fee
convention. [Alpaca regulatory fees](https://docs.alpaca.markets/us/docs/regulatory-fees)
describe intraday accrual and end-of-day posting.

## Before each new delivery

A claim still records only an intention. Before every possible simulated
submission, after checking the original order ID, require a fresh pair
from an independently configured reader. Require it again for the final
inventory confirmation, including the intervening sale confirmation.
An attempted request remains lookup-only even when the reader is down.
A direct evidence callback cannot authorize a new delivery on this binding.
Claim checks for funding, external transfers, settled funds and permission
to reuse proceeds remain independent. The paired account read can veto
the separately supplied evidence. It cannot grant settlement, candidate
selection, a transfer clearance, the IRA subtype or a right to trade.

1. Bracket two independent, ordered bulk reads of the original account
   and every plan asset plus BIL. Include all open orders and a separate
   all-status sweep in each pass. Reserve both extra calls and retain the
   two-second deadline from the earliest data acquisition through handoff.
   Keep the session cutoff and include both sweeps in the rotation budget.
2. Reconstruct the entire intraday prefix, including sales before the
   purchase stage. Require both histories to match the exact delivered
   orders and all partial and final executions. Compare each order's
   original identity, timing, cumulative quantity, principal and price.
   Reject unknown orders, transfers, missing fields, reserved shares,
   open orders and any extraneous holdings. Never substitute fresh market
   valuations for the decision prices.
3. Read activities from one second before the prior close to include a
   debit created exactly at that close. Require every previous-session
   posting to match the first claim's independently checked daily statement
   including subtype, ID, date, creation time and amount. Never consume
   them again. Reject unsupported activity including dividends on this
   bounded path. The primary activity cursor and multi-day inventory
   proof remain separate work. Do not resume an incomplete delivery from
   an empty cursor.
4. Compare the explicit aggregate accrued fee to the verified cumulative
   totals from the order journal, including zero. Require pending TAF
   and other adjustments to be explicit zero, and count each charge once
   in the exact expected cash and power. Keep generic inventory commitments
   unknown in the presence of fees. The new comparison clears only this
   specific debit convention. Stop on missing, early or double posting.
   A positive transfer requires review even if commitments are unknown.

### Transfer stops and the offline comparison

Keep the original transfer fields exactly as observed. If both reads
agree that either direction is unknown or the plan for external transfers
is unavailable, stop with `transfer_unknown`. A reported transfer,
a planned transfer or transfer activity takes priority and requires
`transfer_review`. Also check a positive independent signal against
the account, approved capital, plan, market lineage and observation window
under the current binding before classifying it as a transfer. Preserve the first stop, including
after a restart. Any conflicting or unreliable pair still blocks delivery.
Keep the fenced restore read-only. The one-use owner comparison cannot
clear either stop.

Compare the strict rule in the offline lab against a hypothetical agreement
to suspend before every external transfer. Start the latter only with
fresh account-specific confirmation of settled funds and no pending items.
Require continuing exclusive operation, no planned transfer, an unbroken
checkpoint history and reconciliation of balances, holdings, orders, fees
and activities. Use the same evidence for both comparisons, including
cases where an invisible transfer leaves all observations unchanged.
An omitted field stays unknown. The alternative accepts that residual
risk in the experiment only. Do not add an override to the dispatcher,
change settlement or proceeds requirements, or use a previous rehearsal
as a current confirmation.

## Bound intermediate reports

A final average may hide an incompatible earlier partial. Preserve each
increase from a nonzero cumulative quantity in the simulated observation,
including its cumulative average, the exact execution time when supplied,
and the first time this quantity was observed. Use a bound of four distinct
earlier quantities per order to match the rotation poll budget. Reject a
further advance as an incident instead of dropping any previous evidence.
Require each saved point to match the execution prefix in both normal
and restored comparisons. Unobserved splits are checked for internal
consistency with all available facts. They have no independent price proof.
Reserve 2 KiB per pending observation and 6 KiB per incident for this
bounded record. Empty histories retain the original serialized form.
Successive checkpoints must retain the exact earlier prefix. On an
increase from a pinned nonzero quantity, the next point must also
match that quantity, its average, its first observation bound and
any previously known exact time. Repeated polls cannot move the bound.

For paired confirmations, sample the clock again after the provisional
write and roll back on expiry or a backward jump. Keep the original read
start across late reconciliation too. The paired schedule charges two
additional sweeps per group, including confirmation.

## Re-entry and qualification

After the placement cutoff compare a fully filled daily session using the
same reconciliation against the latest independently pinned ledger and an
isolated fenced restore. Retain the no-send path, manual stops, final time
and byte checks. Only an unstopped active simulation can add the missing
final confirmation. A fenced restore remains read-only. Reject partial
prefixes, missing proof, mismatched receipts and a superseded checkpoint.
Legacy daily bindings remain closed to late comparison.

Exercise formation, a defensive rotation and a return to stocks with
synthetic fields only. Cover a positive CAT debit at the first buy, daily
rounding, later posting, missing and conflicting records, moving display
values, outside transfers, stale reads, restart, recovery and rejection of
a bare callback. Test with disposable PostgreSQL and require the new
cases in offline CI.
