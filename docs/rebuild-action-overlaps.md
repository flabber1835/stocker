# RC1 delivery overlap checks

Select `delivery-v2` for new RC1 decisions under the
[corporate action contract](rebuild-corporate-actions.md). A listed
`stock_movements` delivery is a participant in its source event. Match
its symbol or CUSIP independently, including a delivery identified by
CUSIP alone. Only reorganizations support this delivery list. Spin-offs
and rights distributions use their top-level source and new parties.
Reject malformed lists, ambiguous movements and nonempty lists in
other families before applying any split ratio or dividend exception.
Whenever both ex-date and effective date are supplied they must agree,
including for spin-offs and rights distributions. Check before freezing
a new page and before filtering by session or participant in each current
reader. Processing and payment dates remain separate. A later ex-date
cannot conceal an earlier effective date for either party.
Preserve the original file validation when loading a sealed capture.
Current decisions must still check those rows before using them.
This evidence can only stop a decision or break a price interval.
It cannot authorize a distribution, exchange, payment or position change.
Keep the diagnostic index and the cash buyer study separate.

Use the existing economic dates, processing windows and reviewed listing
scope for holdings, queued orders, aliases and successors. Compare both
parties to every other action on the exchange date before accepting an
automatic or manually reviewed leader exchange. Keep the automatic
reviewer's stricter check across both complete captures. An unrelated
valid delivery leaves the scoped decision alone.

On a captured review, also match every top-level CUSIP against the
current and previous reviewed identities in that symbol batch. An old
symbol carrying a current identifier cannot silently become an empty
review. Check both sides of a rename, retirement or exchange across the
entire gap since the prior trading session. Reject overlapping non-session
events even if the source has disappeared by the next close. Apply the
same screen when rechecking an unpublished preparation, using only
its pinned confirmation and the original capture.

Keep one historical boundary per provider event and affected ticker.
For a delivery CUSIP, also cut a ticker when an explicit symbol and
CUSIP pair in the capture links it on or before the effective date.
For a reverse split with no new symbol field, the existing symbol
also identifies the new CUSIP under the split terms.
Never infer a symbol from an unrelated party, a later event or a fresh
lookup. Keep the source row, its order and its original fingerprint.

New cold formation reports pin `action_scope` to `delivery-v2`. Only
verification of an existing report without this field uses the original
top-level boundary rule. Reject an unknown version and never retry a
refusal under the earlier rule. Preserve sealed request bytes, the
capture format, existing reports, and journal identities. An affected
unpublished decision or interrupted opening may stop for review.
