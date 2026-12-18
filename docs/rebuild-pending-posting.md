# Daily posting of pending dividends

Apply the [pending dividend rules](rebuild-pending-dividends.md) to
scheduled RC1 reviews. Keep every old review and opening representation
when there are no new notices or releases. A review containing either
requires the automatic review checksum and its verified daily capture.
Require an empty manual settlement. Recheck the full set of raw cash rows
on the ex-date for each notice against the dated stock listing. Stop on
a missing, extra, unsupported or conflicting action. Ordinary payments
still require exact review and retain their own settlement rules.

Record the usual stock events followed by the reviewed notices and
releases in order. Reserve each notice source ID once in the existing
opening transaction. Neither event type creates simulator terms, claims,
postings or cash. Store the simulator's own pre-opening share count for
each notice, including zero. The shadow book independently freezes its
own shares. A release must identify one previously retained right in the
approved book with confirmed price evidence, exact gross total and a
confirmation known before the session. It can affect only shadow claims.

Bind the full review and a digest of the original directory to a
versioned rehearsal pin. A prefix on this separate record identifies the
new reviews even if all notices and releases disappear from the opening.
Keep the original 32-byte pins for older and ordinary reviews.
Store the directory digest alongside the opening evidence
so recovery can recompute the original pin without disclosing that path
or assuming the same restore location. Preserve the existing path check
for an unfinished opening. During journal replay, validate the automatic
review and pin, source registrations, complete event sequence and the
simulator quantities reconstructed from earlier fills. An unexpected
claim, reused ID, changed release, missing rehearsal or altered quantity
blocks continuation. Never use current positions to infer an earlier
right or repair a journal.

The approved prior shadow book is the authority for resolution. Store
the reviewed depositary response with each scheduled release, inside
the pinned review. Recheck it against the previous book and the original
review timestamp at preparation and on ledger verification. Refuse
missing, surplus, altered, partial, duplicate or premature releases.

The standalone native simulator also tracks measurements, but has no
scheduled publication or rehearsal tables. Only that mode can skip
looking up a scheduled pin. Either table without the other indicates
an incomplete installation and must stop. Always verify
explicit pending events and markers regardless of mode.
