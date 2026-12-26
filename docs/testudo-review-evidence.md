# Retaining Testudo identity reviews

Keep the exact accepted review bytes with the rolling journal so an owner
can recover a reviewed identity change for a later offline replay. The
first listing in the reviewed additions carries a single base64 copy.
Every affected permanent listing keeps its existing review date, source
reference and SHA-256. Dormant listings retain these fields. The rolling
digest and existing backup of the full listing map cover the bytes.

Older listing maps omit the new field and serialize unchanged. A legacy
review digest alone cannot reproduce the original document. Keep its
original file separately if a replay will require that review.

Call `testudo_registry.review_bytes` on the complete permanent listing
map with the independently retained digest, predecessor and session.
Require one exact copy and agreement across all reviewed identities,
including assets, issuer, security, FIGI, CUSIP and source reference.
Refuse stale, incomplete, changed or conflicting evidence. Retrieval
returns bytes only. It cannot supply approval, modify the current book
or authorize a new observation. Replay must still follow the ordinary
review and admission checks for the exact prior book and date.
