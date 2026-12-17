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
