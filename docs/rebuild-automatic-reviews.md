# Automatic RC1 distribution reviews

The independent reviewer can supply the ordinary dated review for the
[completed-session rehearsal](rebuild-trading-day.md#completed-session-rehearsal).
It runs only on the New York session date, after the SIP delay and after the
separate collection has sealed the day. Collection, offline replay and
backups never call it. The review cannot authorize an order, resolve an uncertain
opening, move shares or report a payment.

Require the verified simulation through the preceding exchange close,
its pinned review and its original observation. Never start from a seed,
fill a gap, replace a missing prepared review or backdate a lookup. Take
holdings and pending entries from the approved plan, plus any BIL held by
the simulator. Require the same classified asset UUID, literal ticker and
exchange in both dated inventories. Keep the prior issuer and CUSIP for
continuing names. A new stock needs an unambiguous dated cash-dividend
CUSIP during its observed listing interval. Verify every CUSIP checksum
and look it up afresh against the active US equity directory. A first BIL
listing or uncertain identity needs explicit review.

Request all qualities and action types again for the exact symbols over
the full processing window. Reject incomplete results and compare with
the market-wide capture in both directions, including provider identities
and terms. Check overlapping past distributions against yesterday's
capture. Only ordinary USD cash dividends can pass automatically. Other
actions, disputed identity, changed historical evidence and unsupported
terms require an operator.

Independently request literal raw and dividend-adjusted SIP bars on both
sessions. Verify both raw observations against their sealed inputs.
Quiet names must have unchanged prices across adjustments. For an
ex-date dividend require the same bounded price-factor evidence used in
formation, in addition to the matching rate and payable date. These
separate Alpaca observations can detect discrepancies but share a provider.
They cannot prove the absence of unreported events or timely publication.

Publish one private `reviews/YYYY-MM-DD.json` in the existing format by
atomic create, with a reference binding the dated evidence and observation
time. An existing file wins, including a concurrent manual publication.
Invalid or unresolved reviews keep blocking. Never replace a review or
modify the original batches. The rehearsal still verifies and pins the
review and checks settlement under its existing rules.

Use the existing 80-character reference field. Encode `auto:`, ten decimal
UTC epoch seconds, a separator and 64 URL-safe base64 characters. The
payload contains the full SHA-256 of the verified daily receipt bytes
followed by eight bytes of the provider evidence fingerprint and eight
bytes of a checksum over that fingerprint, the receipt hash, observation
time and canonical review contents. The checksum detects accidental edits
before the journal pins the review. It cannot authenticate a deliberate
rewrite by someone with access to the directory. Automatic reviews never
carry supplemental manual settlement instructions.
The receipt binds the capture time, inventory and input digest. Reject
a missing or different receipt on reuse, including before an opening is
prepared, during offline replay and when checking recent publications.
Never refetch prices or actions for an opening with an automatic review.
Separate checks for terminal leader identities still apply.
Reserve the prefix `auto:` followed by a digit for these references and
reject malformed ones. Other references keep their manual review behavior.
For a prepared opening, read its original reference by both session and
plan request ID from the simulator journal.

After a host move, an already published prior close may use its saved
opening evidence to validate the previous review. Require the exact account,
request, digest, listings, distributions and absence of settlement or
leader exceptions. Keep unfinished openings pinned to their original
directory. A changed review or an exceptional settlement requires manual
review. Reject a raw versus split-adjusted price difference on either date
for any name under review, even when both dividend queries are quiet.
