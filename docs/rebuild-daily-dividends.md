# Separate ordinary dividends on one ex-date

This extends the one-component limit in the [RC1 daily action
contract](rebuild-trading-day.md) for reviewed ordinary USD cash payments.
Keep the [automated review](rebuild-automatic-reviews.md) requirements on
listing, identity, source coverage, gross price evidence and receipt checks.
Reject special, foreign, non-USD, disputed and due-bill terms. A name
change, split or merger must never be folded into a payment group.

Keep the existing object under `ordinary[security_id]` for one payment.
For two or more payments, require an array of objects ordered by provider
UUID. Each object has `provider_id`, `per_share` and `payable`. Require
distinct nonzero IDs and distinct amount and payable-date pairs on that
security. Require the same ex-date and confirmed listing throughout.
When supplied, declaration dates cannot follow the ex-date and record
dates must lie between the ex-date and the payment. An effective date
must agree with the ex-date. Reject missing or extra payments and a
single amount offered in place of a group, even for the same total.
An unreviewed simulation keeps its one-payment limit.

Only the independent price check adds the rates. Use exact arithmetic
and the existing raw and dividend-adjusted observations from the previous
session and the ex-date. Require a confirmed gross rate within the
existing tolerance. Require every proper subset to be below the lower
bound by testing the sum less the smallest positive component. If the
prices cannot distinguish those cases, stop for operator review.

The sealed receipt and review bind all component identities and terms.
Recheck each on preparation and replay. Only an explicit grouped review
can support multiple ordinary terms for the same security in the journal.
Each source keeps its own event, entitlement, due date and settlement
receipt. Keep the original shadow settlement lag. Never infer an account
credit, split a combined posting or change PAPER authority.
