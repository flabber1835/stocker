# Verify terminal leader evidence before reuse

Compute the final leader marks, including cash consideration, and any
same-day identity confirmation before saving the scheduled opening.
For an exceptional opening, store a versioned SHA-256 digest in the
opening action evidence in the same transaction as the rehearsal.
Bind the original review pin, market input digest, complete terminal
price map and confirmation, including its timestamp and exchanges.
Keep the existing review and input digests intact for pending dividends,
receipt verification and restore. Ordinary openings need no new field.

Check the separate evidence before resuming a simulated opening,
including a direct simulator invocation, and when reading the marks
for collection or projection. A changed price,
lost confirmation or disagreement between the two records requires
review before proceeding. Never repeat a provider lookup on retry.
An offline restart still requires explicit review of an unpublished
exceptional opening, even with an intact digest.

Verify the digest in journal replay and backup checks when present.
Keep already published older sessions readable without regenerating
their confirmations. An older unpublished opening with terminal
evidence and no digest requires review. Never synthesize a missing
digest from the records being retried.
