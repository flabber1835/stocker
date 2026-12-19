# Historical SIP response checks

Before saving an equity price page or accepting a replay, check its response
for explicit errors, required continuation metadata, requested symbols,
valid session timestamps and duplicate rows. A null continuation ends the
request. Reject empty, whitespace-only, repeated and non-text continuations.
A failed page must stop the batch. A retry may reuse previously validated
pages and fetch the missing page. A gap in a completed, error-free history
remains a gap under the existing listing rules. Never fill it with a price.
The single-session reader must also reject explicit provider errors before
it updates its cache.

Apply the same response and continuation checks to SIP auction pages and
the option contract pages used to verify listings. Reject either an
`error` or an `errors` field before saving or replaying a page. Require
data on each page that promises another page. For auctions, check the
requested symbols and session dates and reject duplicate symbol and date
pairs across pages. A complete response can omit a closing print. Leave
that listing unconfirmed under the existing evidence rules.

## Bound market-data downloads

Read at most 32 MiB plus one overflow byte per response through the Alpaca
market-data reader. Reject oversized replies before decoding JSON. Preserve
the transport failure on a short declared body and the exact Decimal and
duplicate-key checks. PAPER order responses use a separate client.

For each corporate-action processing window, split by calendar year as
before, accept at most 1,024 pages, 1,024,000 rows and 128 MiB of compact
JSON page content. Check every page and its event identities before adding
it to the result. Check a 15-minute elapsed budget before and after each
online page. A request already in progress retains its transport timeout.
Refuse the whole unfinished window on any limit or validation failure.
Previously completed calendar-year captures remain usable. Retain the
existing research receipt size and integrity checks and never impose a
download deadline on offline replay.

For OpenFIGI and SEC reference data, check the remaining declared body
length after bounded reads. Even a valid JSON prefix cannot authorize
classification or renew issuer evidence when transport ended early.
Handle a short body as a transport failure under the existing retry
limits. Oversized replies and fully received malformed JSON still fail
their original checks.
