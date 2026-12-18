# Keep dated review evidence when an earlier close is blocked

## Independent observation

The private simulator can finish collecting for a later session even
while its preceding decision is missing. Preserve the [market
receipt](rebuild-collection.md) first. A separate failure to collect
distribution evidence leaves that receipt intact and the alert active.
There is no approval, simulated opening or change in account authority.

After the SIP delay on the session date, the scheduled reviewer can use
the latest published, pinned listing review as a bounded set of lookup
keys when the predecessor is behind. Do not predict the next portfolio.
Use at most twenty stocks plus BIL. Require the original dated listing
inventories, unchanged classifications, and two consecutive sealed
observations. No new lookup is allowed for a prepared opening or an
existing review. An origin without a pinned listing review, a missing
inventory, a missing receipt or incomplete provider observations still
needs attention.

Keep one immutable, owner-only `review-evidence/YYYY-MM-DD.json` of at
most 2 MiB. Bind the simulation identity, both receipt hashes, original
listing identities, observed UTC time, independently matched CUSIP asset
fields, complete scoped action response and both raw and dividend-adjusted
SIP observations. Preserve decimal precision. Check the checksum,
canonical bytes, exact session, file permissions and completeness on
reuse. Include these files in local backup and restore. Existing backup
generations without this optional directory remain valid. As with other
local hashes, this detects damage and cannot authenticate a simultaneous
replacement of all local records.

## Delayed decision

Only applying ordered [offline replay](rebuild-local-replay.md), or the
ordinary reviewer after the gap closes, can produce the missing review.
Read-only assessment must leave the files unchanged. Stop at the first
missing proof. Never replace a published or unresolved review, invent
a missing prepared review, use later provider data, or use a current
directory to identify an earlier listing.

Require the actual verified preceding plan, its pinned review, the
original observation pair and the exact same security IDs, listings,
issuers, CUSIPs and funded BIL scope. Reapply the ordinary automatic
review rules to the recorded provider responses. A new name, a changed
scope or unsupported terms still require operator review. The existing
`auto:` time identifies the original observation cutoff. Delayed
reviews additionally pin the full observation file digest and the time
of the later decision. An ex-date notice can preserve an unpriced right.
Do not introduce an external payment approval during catch-up. A supplied
approval needs independent review and a missing approval can wait until
a later session. Never grant spending authority or place historical
orders. The ordinary observation and publication rules remain unchanged
on days without a gap.
