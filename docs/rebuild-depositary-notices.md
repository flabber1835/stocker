# Retrospective US depositary payment evidence

Use an independently reviewed, private snapshot of the depositary's
public dividend history as a second witness. This reader only reports
terms. It cannot create an entitlement, replace the market-data receipt,
or establish that a payment was known on an earlier trading day.

## Scope and trust

Support the full JPMorgan ADR dividend history response for a
checksum-valid CUSIP. The caller must independently verify the issuer,
security, USD-per-receipt basis of the linked notices and original
request. Retain the response and retrieval timestamp. Pin the reviewed
source, request, timestamp, USD basis and exact response digest outside
the source file. The response omits the requested CUSIP and explicit
currency of the receipt payment. Do not infer either from the underlying
foreign currency. Never generate approval from an untrusted response
during replay. The separately verified inputs and selected policy must
be part of the study identity.

Require the complete, unfiltered revision history in one response, at
most 250 entries, with exact counts, ordering and no continuation.
Refuse errors, duplicate keys and invalid dates. Historical entries
outside the record date may predate electronic notices. Check all
record dates and reject reuse of an affected work ID or document
identifier outside that date.

## Distinct payments and revisions

A work ID represents one distribution. Require one PDF identifier per work
and one work per PDF identifier. XBRL links are checked only for format.
Underlying exchange terms are consistency checks, not a currency conversion.
Use increasing sequence numbers and
nondecreasing announcement dates, one initial version, optional
amendments and at most one terminal final. A changed record date,
payable date or receipt ratio, cancellation or later correction requires
further review. Separate work IDs may have the same payment date.
Keep net and gross separate. Require exact gross less withholding and
fees to equal the published net amount on each version. Reject unsupported
deductions or new fields. Keep the latest status and publication date
visible even when the payment is provisional or late. Never turn a
provisional figure or a later correction into an earlier final amount.
