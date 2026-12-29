# Historical ownership evidence for Aegis Max

An unpaid dividend can outlive the position that earned it. When a different
cash distribution first appears after its ex-date, the current portfolio
cannot prove whether a book held the listing on that earlier date.

For dates inside the [reviewed epoch](aegis-max-daily.md), use the existing
v7 archive pinned by `deploy.aegis_max.FROZEN`. Read and verify the complete
file before using its contents. Match the exact security ID and ticker in
`inputs/symbols.csv` in both directions. The source string on a pending claim
is an opaque payment reference and does not identify the security.

Check both the preceding XNYS close and the ex-date close. Use the session
list and each indexed start date to locate the two rows in `books/held.npz`
and `books/qty.npz`. Check the main book, all monthly launches including
warming helpers, and conservatively all other archived paths covering either
date. This includes a launch or retirement between the two observations.
Require a complete roster, contiguous row counts and paired IDs and quantities.
The prior close determines ownership. Also require absence at the ex-date
close to exclude same-session exposure visible in these daily records.

Only return affirmative evidence when both dates are covered and every
applicable position row excludes this security. A missing or changed file,
ambiguous identity, incomplete evidence, ownership on either date or a date
outside the archive leaves the existing conflict check in force. Share the
answer only within one comparison of the same ex-date and listing. Recheck
the archive on each independent replay.

This evidence only addresses historical shadow ownership. It cannot amend a
capture, release a claim, change an accepted book, prove broker holdings or
authorize a credit. All other corporate action checks still apply.

## After the frozen epoch

Use the same two-close rule for later ex-dates. Require both dates in
accepted daily history. The first session after the frozen boundary lacks
that pair and remains subject to review. Start from the already verified
state under the writer lock. Bind its serialized checkpoint and positions
to the tip entry and check the tip digest whenever provided. Verify each
previous digest through the preceding XNYS session without skipping a day.

Derive voters and warming helpers from the monthly launch calendar and the
controller's maturity and seat counts. Check every roster against the
marks, ballot and retained position keys. If a marked helper retired on
either date and its final positions were omitted, the evidence is incomplete.
Require the currently matched security ID and symbol on an unchanged listing.
The caller must independently rule out an identity change since the older
earned right. A gap or ambiguous quantity leaves the prior conflict in force.
