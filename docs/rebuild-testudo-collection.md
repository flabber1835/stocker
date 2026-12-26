# Connect a retained daily collection to Testudo

Use a separate RC1 collection database and private capture directory.
The [Testudo journal](rebuild-testudo-daily.md) remains offline in a
different database. A simulation failure cannot prevent independent
capture. A market receipt grants no trading authority.

Read the original daily receipt, catalog, quotes and actions together
in a read-only database snapshot. Match a separately retained SHA-256
of the complete receipt. Roll the previous screened history through the
existing RC1 panel builder. Never infer prior listing eligibility from
a later inventory. The caller keeps the preceding panel and its evidence,
pins the reviewed identity mapping and publishes the resulting tape to
Testudo only after successful validation. A reconstructed initial panel
remains research data even after later verified observations.

For every eligible listing, independently establish the current Alpaca
identity, Testudo permanent security ID, issuer and positive multiplier
from the native continuous signal units to archive units. Pin the complete
map with `link_digest`. Retain links across sessions, including through
periods when an instrument is absent. Neither a matching ticker nor today's
quote is evidence for an unknown historical identity. Require the prior
archive signal close for each holding and proposed entry, supplied by the
prior leader basket or separately pinned from the preceding tape.
Require the preceding panel to reproduce these and all prior leader prices
within relative floating-point error of 1e-12. Missing continuity blocks.

Use the native screen, ranking inputs and 254-session measurement windows.
Keep raw valuation prices unchanged. Scale signal opens, closes and histories
together. Resolve rankings and ties on Testudo IDs, never on ticker or UUID.
The lower-level adapter accepts reviewed ordinary cash dividends in Testudo
IDs. For retained receipts require exact symbol and independent CUSIP,
one domestic ordinary payment and the common RC1 parser. Refuse ambiguous
classes, pending depositary terms, other effective holding events and
unresolved rights until reviewed. An ex-date admission has no entitlement.
Block an overlapping event for a pending admission for review instead of
posting a dividend. BIL is separate from the shadow book. The simulated
account must check its own BIL events.

At the receipt boundary compare fingerprints for earlier effective terms
affecting currently held stocks across the overlap of the two processing
windows. With holdings, always require an independent pin of the preceding
daily receipt, even if the current collection shows no events. At the first
historical transition only, an uncatalogued prior panel may use a separately
reviewed complete action capture pinned with `boundary_digest` for the prior
session's processing window. This exception cannot replace a later daily
receipt. A late addition, revision or disappearance blocks
the decision. Identical terms remain valid and old processing dates which
aged out of the current window do not cause a conflict. The guard concerns
the current holdings and adjacent captures only. It cannot establish
earlier revisions affecting past holdings or unseen source records.
No broker configuration, order interface, scheduling or deployment change
is part of this adapter.
