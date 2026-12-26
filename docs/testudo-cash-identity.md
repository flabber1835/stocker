# Asset identity on cash postings

For a dividend credit or withholding entry with a non-null asset ID, match
that UUID to the reviewed account asset for the claim's symbol. Apply the
same check to opening-day activity and earlier pages. Reject a mismatch,
malformed ID or missing account mapping before using the cash. A matching
ticker cannot override a contradictory identifier.

Some historical activity records omit the asset ID or supply null. Keep
the existing entitlement, account, symbol, date, status, amount, currency
and previous cash checks for those records. A fee remains subject to the
separate fee and prior-fill checks.
