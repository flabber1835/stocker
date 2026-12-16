# Seal the scheduled listing inventory independently of review

During the configured shadow evening window, capture the same-day inventory
before looking for a distribution review. Keep the listing date bound to
the provider observation. A completed inventory can be read on a later date
by the dated rehearsal, but the missing review continues to block simulation
and publication. Never manufacture an observation for a past session.

Retry transient reads including unavailable OpenFIGI batches within the existing
attempt and time bounds. Stop with a sanitized alert for an unverified inventory,
a permanent failure or exhaustion. Recheck the clock after inventory collection.
Manual one-shot rehearsals retain their review-first contract.
