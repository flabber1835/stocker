# Review issuer filings for PAPER admission

Only the execution layer uses this optional input. Existing decisions
and their receipts remain unchanged. Version 1 snapshots remain readable
for migration of quarantines and the earlier filing's CIK. They cannot
approve new purchases. Refresh them before a new admission.

## Prepare an independent review

Check the [SEC ticker and exchange directory](https://www.sec.gov/files/company_tickers_exchange.json)
and the original issuer filing independently. Verify that the registrant
is the underlying operating company and that the filing ties each
depositary class, its represented shares, trading symbol and exchange to
that company. A bank, fund, another registrant or a reference to a
different security cannot supply this evidence. Record the SHA-256 of
the exact original HTML. Do not have the running collector approve its
own response.

Store an owner-only regular file `STATE/issuer-reviews.json` with mode
0600 in the private state directory. Use a JSON array of at most 64
reviews, one per operating CIK. Each object has these fields.

| Field | Required value |
| --- | --- |
| `cik` | Ten digits, padded on the left with zeroes |
| `issuer` | Company name matching the SEC directory and visible filing text |
| `url` | Exact HTTPS SEC archive URL under the unpadded CIK and 18-digit accession directory |
| `sha256` | Lowercase SHA-256 of the independently reviewed HTML |
| `reviewed` | Aware UTC time of the independent review |
| `kind` | OpenFIGI ADR, GDR or NY Reg Shrs |
| `exchange` | Exact SEC venue |
| `symbols` | All SEC class symbols at that venue, using hyphenated class spelling |
| `statement` | Exact consecutive visible text of the positive class statement, including representation, symbols and venue |

Supply the literal statement with whitespace collapsed between HTML
elements. The bounded reader supports explicit American or global
depositary shares or receipts representing stock or shares, and explicit
New York registered shares. Keep the entire statement together in one
table row or paragraph. After the class description, the only terms
must be the exact uppercase symbol list and the venue, in that order.
Do not borrow symbols or exchange names from adjacent rows or prose.
The reader accepts a single-letter class suffix
without the separator in the statement only if unambiguous in the
full directory, including quarantined rows. Both the raw normalized
classes for the CIK and venue and the classes eligible after quarantine
must exactly match the reviewed list on refresh and on cache load.
The reader does not use ticker prefixes or infer a basis from names.
Use a fresh review if the bytes change. Invalid input blocks maintenance.

## Refresh and admission

Run the existing [issuer maintenance command](rebuild-issuer-reference.md#private-host-cache).
Read the SEC directory and at most one outstanding filing per attempt.
Only the exact reviewed SEC URL may be requested. Redirects, other
origins and alternate archive paths are refused. Recheck every directory
association on every maintenance pass. More than one new filing may
require several passes, subject to the hourly retry limit. Resume after
the last attempted CIK in review order, wrapping back to the start.
Save that position even on a failed filing read to avoid starving the
other issuers. A partial
result requires attention. A prior matching confirmation retains its
actual fetch time. A directory refresh cannot renew it. Require review,
fetch and directory observation within thirty days, including at dispatch.
The digest-checked snapshot binds the entire review and confirmation.
Preserve earlier issuer restrictions after a review disappears. Missing
or failed proof blocks all classes of that known issuer. The existing
sticky quarantine also applies if a ticker is reassigned.

No filing is requested by the opening, no symbol is preapproved in the
application, and this maintenance cannot initialize trading authority.

## Queue health

After the inventory supervisor attempts maintenance, publish an
`rc1-issuer-queue` journal line with counts only. Compare the current
private review list with the last verified directory and filing
confirmations. Report confirmed reviews, pending filings, reviews
expiring within a week, expired reviews and future dates. Separately
report any outstanding directory restriction reflected by partial
maintenance. The observations are advisory. Do not change execution
eligibility, refresh ages or contact a provider for the report.

The ordinary schedule can try one filing per successful market day.
Compare pending deadlines in order with future 12:30 New York inventory
slots, starting tomorrow. Flag capacity risk if any deadline has too
few slots even under ideal conditions. Conflicts, outages, retries
and slow inventories can reduce actual capacity. For example, 64 new
reviews with 30 days left cannot all fit the ordinary schedule.
Recheck the review file for expired proof and use supervised extra
maintenance where appropriate. A missing or invalid local source
produces an unavailable report. It cannot fail inventory.

## Optional evening maintenance

Stage the optional issuer pair separately with
`shadow_host.py stage-issuer "$REVISION" "$STATE" "$NEW_DIRECTORY"`
using the installed isolated interpreter. Ordinary staging omits it.
Only install and enable the separate timer after an operator chooses
extra SEC reads. It has no database dependencies or trading triggers.
Never perform catch-up wakes. Run at 18:25, 20:25 and 22:25 New York
time every day, including weekends. Ignore launches more than five
minutes late and limit each job to 30 seconds.

Do nothing without the private contact or unless a previous partial
snapshot still needs an unexpired filing. Require the same existing
cache and maintenance lock. Keep the one-hour cooldown, the original
rotation cursor, one directory read and at most one filing per pass.
Three additional daily attempts provide up to 90 opportunities over
30 days. Human review dates, missing proof and provider failures
still limit progress. Keep a partial result visible via the issuer
warning and queue summary. Do not enable purchases or refresh a
review date. No evening pass can initialize or replace a lost cache.
