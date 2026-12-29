# Aegis Max daily research

## Late dividend evidence

Keep the original prior-action check. Only a prior-action conflict on a
native close can request the two comparisons below. Apply them to the
overlapping-history check for required securities and for sold securities
with outstanding claims. Preserve both observations, their hashes, earlier
approvals, payment evidence and all broker checks.

* A single foreign cash distribution with an earlier ex-date may change
  its boolean special flag. Require identical typed terms, ID, symbol and
  valid CUSIP, a single component on that date in both captures and an
  existing ordinary dividend claim on that date with the same future
  payment date. Foreign distributions already require independent adjustment
  evidence regardless of that flag. Never extend this to grouped, terminal,
  domestic or newly earned payments or infer an absent listing CUSIP.
* An additional cash distribution can enter at the far edge of the
  90-day processing window after its ex-date. Require the same verified
  listing and CUSIP, unchanged previously visible terms for that date,
  no required holding, entry or prior leader, only strictly older
  dividend claims, and [independent proof of no ownership](aegis-ownership.md)
  on the preceding close and ex-date. A current flat position alone cannot
  prove this. Missing history, an in-window addition or a change to an
  existing payment stops the close.

Both comparisons require valid foreign cash rows in USD or with no
declared currency, identical record and ex-dates, and future pay dates.
Validate every component. For dates after the frozen archive, use
the accepted position history linked to the current checkpoint as
specified in the ownership proof. A gap or unverified date blocks
automatic resolution.

Screen the actual capture with only the prior comparison adjusted. In a
second in-memory pass restore the earlier flags and omit only the newly
visible rows. Require the same full market panel. From the same accepted
checkpoint and controller evaluate both paths through all books and
compare the serialized checkpoint (including every claim and cash
balance), marks, ballot and decision before publishing. Record the
specific rule and event fingerprints in the new daily entry. Unrelated
conflicts still stop both paths. Replay the same proof on cold rebuild
and PAPER verification. No fresh vendor requests during replay.

When a previously untracked rename without a stored CUSIP qualifies for
a new price window, record the symbol pair and listing ID in the new
entry. Preserve the committed history and the independent incident hold.
These checks confer no permission to clear an incident or submit an order.

## Forward continuity and notice review

Derive the forward multiplier from the final adjusted signal and its raw price
exactly once. Reject unknown units and require continuity for every listing
at the boundary. Keep the original frozen history and the earlier seed as
evidence. A corrected release binds a distinct seed and lineage.

Carry forward announcements in the checkpoint through overlapping observation
windows. Require review for a conflicting change or disappearance and validate
dividend chronology with the shared parser. Keep unavailable terms unknown.
Surface upcoming unsupported events and missing identities before they become
blocking. Reuse an already confirmed issuer only with matching UUID, FIGI
pair and symbol. Keep first-time issuers unresolved until supported by dated
evidence. Replay the same decisions without looking up current information.
Diagnostics do not change strategy selections or authorize execution.

Inspection must take the existing exclusive lock without creating a file.
Require a current published status, no attention marker, a complete committed
context set and byte agreement with the retained contexts and history. Refuse
a missing cache without publishing one. A competing process reports contention
without changing the active writer's evidence or approvals. Only the lock
holder may record or clear a review. If a matching retained supplement already
exists, validate and reuse its original bytes. Never ask a provider for a
replacement for a committed or retained date.

The active writer can restore a missing current supplement from its verified
retained original. A missing older committed supplement blocks normal restart.
Keep the writer stopped, run a separate detached verification through the
last accepted date and compare the affected original against the committed
supplement digest. Restore only the missing file from those verified bytes
under the writer lock. Preserve all conflicting evidence for review. Rerun
the guarded close and independent inspection before resuming.

PAPER preflight and opening compare every retained context and dated decision
with the primary copy under the same writer lock. Pin both sets of files for
each authorization check. Lookup-only recovery can tolerate absent mirror
files when all primary evidence is intact and surviving copies agree. A
recovery lock never satisfies an opening authorization. Existing attention,
hold and journal protections still apply.

Only a writer may promote the matching staged checkpoint. Store an independent
dated copy of native context and accepted history in the private recovery
directory. Record the failing stage without logging vendor payloads. An input
that conflicts with a saved observation is a review event. If the native
session was never captured, halt rather than backdating a later observation.
Writer and PAPER replay use one deterministic transition and compare canonical
bytes. Neither projected wealth nor observed fills feed back into the stock
selection process.

Keep the existing Testudo collector, journal, approved evidence and disabled PAPER
configuration intact. Run a separate unprivileged research process after the
collection deadline. Start only from an independently pinned reconstruction of
the reviewed v7 Testudo portfolios. Recreate all necessary active and warming
books, verify against their recorded histories, and retain their own entries,
lots, group stops, drift orders and payables. Never seed a new helper from
another helper or reconstruct the votes from the account.

For each consecutive XNYS session require the original daily capture, dated
market observations and complete helper roster. Recompute the 20-slot books
in their own price units. Form the monthly book at the first trading close
using four prior rankings. Respect the 126-session band warm-up separately
for each launch. Pass the resulting contemporaneous marks through the same
Aegis Max controller. Detect missing and conflicting evidence and retain a
retryable alert instead of fabricating inputs or skipping dates.

Keep new research state and integrity checks separate from the original
collector. Execution proposals must preserve the exact exposure, including
nonstandard fractions. Neither data collection nor a scheduled close can
approve an order. No trading permission, automatic broker opening, or change
to the account journal is part of this release.

## Continuation and restart

The fixed research archive begins January 4, 2016. Its measured decisions
start July 11 after warm-up and end December 24, 2026. Keep this archive
unchanged. The seed contains the core book, 60 next eligible voters and two
warming portfolios, 254 closing marks per listing, the 20-day raw dollar
volumes, prior rankings, delayed cash terms and SPY history. Validate each
book against its independent frozen NAV and the common ranked history.
Keep the seed, reviewed boundary actions and installed code hashes pinned
outside the mutable cache. The archive hash is pinned in the replay code.

Read the native observation from the separate immutable Testudo evidence
database in read-only mode. Keep each same-day [supplement](aegis-context.md)
even when an earlier decision is blocked. Refuse a missing session or late
recapture. Advance only one adjacent exchange session at a time. Check raw
opening and close units, listing UUID, ticker and FIGIs. Carry the reviewed
issuer and any verified CUSIP. Warm new listings and require issuer review
before ranking. Require matching codes for held dividends and required splits.
Stop on a conflict affecting a required position or prior leader. Reset an
unheld rolling price history across an unexplained structural action.
Accrue ordinary USD distributions on the ex-date and release the cash on
or after its payment date. Exceptional events need explicit review.

### Reviewed cash-only exits in helper portfolios

An original session can include an eligible common stock with no bar because
a cash acquisition closed before the open. A missing price alone never
establishes this. A release can carry reviewed, dated evidence for that
exact observation. Check the receipt, immutable payload, prior identity,
FIGIs, issuer, last session, absence of all opening and closing marks and
both action windows. Require exclusive helper ownership. A main position,
entry, previous leader, existing claim or contradictory term requires a
separate review. Preserve the archived vendor bytes. Bind the accepted
terms into the journal and replay them through the same settlement code.

Use the frozen research convention for a completed all-cash deal without
a separate later payment date. Convert the holding before opening trades.
Include the proceeds once in opening value, with no sale fee. Release the
slot into ordinary cooldown. Credit modeled cash at the decision close.
It cannot fund that opening. This timing assumption applies only to shadow
capital. It says nothing about a broker's posting time. Never manufacture
a quote, include the terminated listing in the rank or carry its price
history over the gap. Keep ordinary missing-price checks for every other
listing. A new event requires a new review.

The first record uses [Nasdaq ECA 2026-985, updated to closed](https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2026-985)
and [the buyer's closing announcement](https://www.proofpoint.com/us/newsroom/press-releases/proofpoint-completes-acquisition-varonis).
Varonis common stock last traded December 24, 2026. The deal closed before
the December 28 open for USD 49.75 a share. The CUSIP comes from Nasdaq.
The seed had no CUSIP for this listing. Match the prior listing UUID,
symbol, SEC issuer and both FIGIs independently. The original observation
had no applicable vendor terms and no executable price.

One locked writer publishes a dated JSON record containing votes, marks,
holdings, [market inputs](aegis-market.md), next target and hashes linking
the prior record, observation, context and new checkpoint. Write the
pending checkpoint first, publish the dated entry, then refresh the cache.
A retry accepts only a matching entry and checkpoint. On restart replay the
archive and every appended controller input, verify the evidence links,
recompute ballots and decisions and check the latest holdings and NAV.
The local digests detect inconsistency. They assume a trusted host owner.

Use the [research timer](aegis-timer.md) for `close`. Run the same executable
with `check` to verify currency without collecting or appending a close.
A failed close exits nonzero. After successful lock acquisition it also writes
`ATTENTION` in max-state. Lock and runtime errors go to the service journal.
Keep a dated first-failure receipt under `reviews` for each affected close,
including the expected date and presence of its supplemental file. A later
successful retry clears the alert and leaves the failure receipt for audit.
Treat a stale status or missing service run as incomplete even when no marker
was written. Investigate the first uncommitted session and use only retained
dated evidence. A same-day outage can require manual review. Never roll a
prior signal forward as a substitute. The [opening adapter](aegis-max-execution.md)
consumes only a verified tip and separately reconciled opening inputs.
