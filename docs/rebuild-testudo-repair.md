# Recover missing Testudo market observations

Keep the primary inventory and capture jobs independent. Recovery uses
the verified Testudo journal close and checks the exchange calendar and
actual close plus the SIP delay. Only sessions after that close are
eligible. A seed and a native close both qualify as anchors. Do not
depend on an RC1 publication. Require an isolated, offline planning
database with no rehearsal or publication and take the collection lock.

Retry only the current exchange date, with its own previously recorded,
complete dated catalog. Never acquire or complete an inventory during
repair. An older gap does not prevent today's collection. Report older
missing or retrospectively collected observations for owner review.
The timer cannot recover a past session or generate an approval.

For a manual investigation, use `prepare_review` with the verified
preceding journal tip. It describes only the next uncommitted date.
Bind the exact session, predecessor, original dated catalog digest and
the receipt digest if one exists. Verify any existing retrospective
receipt including its price basis. The canonical bytes are available
to pin for review. Preparing a review never downloads historical data,
approves a receipt or authorizes the next close.

Owner approval of the missing-date report permits `manual_capture` to
retrieve that single observation using the existing price-basis and
retrospective timestamp checks. Review the result separately. Advancement
through a retrospective receipt requires the owner's digest of the new
report including the recovered receipt. The two approvals cannot substitute
for one another. A native receipt still uses normal sequential replay.

If the observation schema is installed, first import the reviewed receipt
using [the database enrollment step](testudo-observation-replay.md).
Pass the approved recovery digest to a single manual rolling advance
through `recovery_sha256`. It cannot substitute for an identity review.
The scheduled worker never supplies that value. It reports
`TESTUDO_OWNER_REVIEW_REQUIRED` for historical gaps and for recovered
receipts awaiting review. The independent check also reports approaching
identity gaps. Neither warning changes the committed book.

Restoring a blank host deliberately creates an empty local vault. Before
enabling routine retries, verify the restored inputs and create and
independently pin a new local generation. Missing pins or an interrupted
backup rotation block the retry job. An empty vault cannot stand in for
proof that a receipt was never previously sealed.

Preserve existing receipts. Never download a replacement for a missing
sealed observation. Require restoration from the retained backup in that
case. A present file still needs the normal complete verification before
the offline close can consume it. An unresolved date blocks sequential
advancement. Recovery does not advance the book, replay orders, access
an execution database or grant any trading authority.
