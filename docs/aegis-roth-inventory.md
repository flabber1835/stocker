# Invested Roth inventory comparison

This is a disconnected exercise under [continuous operations](aegis-roth-continuous.md).
The caller supplies two independent synthetic reads bracketed by UTC timestamps,
the expected UUID and private account number, the complete union of held
securities and new targets (up to 41 including BIL), and the lower bound
for an unfiltered activity query. No transport, clock query, database,
credential, trading authority or settlement decision belongs here.

Both reads must fit in the same two-second freshness interval. Require the
same active unrestricted USD identity, 1x account and configuration, correct
fractionable asset UUID and ticker pairs, long quantities, available shares,
open order reservations, cash, buying power, obligations and activities.
Compare keyed records, not response ordering. Moving market values, equity
and P&L are excluded from the inventory proof. A flat account must still
have no long market value. Short value must always be zero. Any open order
or unexplained reservation blocks commitment clearance. Retain its identity
for separate original-order reconciliation. Refuse a saturated 500-order
result. Any new exposure calculation still requires the sealed close.

Use the [activity cursor contract](https://docs.alpaca.markets/us/reference/getaccountactivities-2)
with 100 entries per full page, a final short page, at most 16 pages and
the preceding last ID as the next token. Reject gaps in this chain and
duplicates within a read. Compare the two complete sets by activity ID.
Retain execution detail, including partial fills, and signed cash postings.
Hold unrecognized events for review. In a rolling pair compare with the
previous independently trusted snapshot for that account. Preserve all
overlapping IDs and their evidence exactly. The new exclusive lower bound
must precede the start of the earlier pair, including its activity fetch.
Drop earlier records only when the provider's
creation timestamp proves they left the interval. A trade date or a fill
timestamp cannot prove that a delayed fee aged out. The next consumer
must persist the original IDs and anchor before advancing. It must reconcile
positions and cash to the execution journal independently.

Provider creation and execution timestamps can carry nanoseconds. The
read boundaries and cursor use whole microseconds. For these comparisons
only, round any nonzero fraction of a microsecond up to the next
microsecond. This preserves the exact exclusive lower and inclusive upper
tests, including at rollover. An event one nanosecond after a cursor
remains in the window. One nanosecond after receipt is too late. Keep
the full original timestamp string in the input to each record digest so
two distinct wire values in the same microsecond still disagree.

Each private snapshot carries a sorted, unique set of account-scoped SHA-256
digests covering all activity IDs observed since the independent anchor.
Retain the ID digests after aging out row details. Reject any return of a
retired ID, even after a change to its creation time or amount. Bound the
set to 16,384 distinct activities. Exhaustion blocks a new snapshot until
a separately reviewed, durable continuity mechanism is provided. Never
discard earlier IDs automatically or restart from an empty history.

An external transfer can be planned before it is visible at the broker.
Require separate operator evidence to distinguish a plan from an observed
zero. Preserve missing transfer fields, pending transfers, posted transfer
events, unresolved adjustments and unknown fees separately. A planned or
observed transfer requires a stop and separate owner review for continuity.
Carry that review flag across reads even after the transfer fields return
to zero. A new anchor after owner review belongs to the separate journal.
Reusing any prior activity ID with a later creation time is a conflict.

[Account-level charges](https://docs.alpaca.markets/us/docs/regulatory-fees)
can be pending intraday and posted later. Keep accrued and pending regulatory
amounts as distinct facts since they may overlap. Expose new posted fee rows
once by ID. Never subtract them again from observed cash, equate an accrual
with a final debit or allocate a fee to an order without proof. Only report
zero observed commitments when all relevant observations are explicitly
clear. Otherwise leave the amount unknown. A stable pair conveys no
spending authority or proof of settled cash.
