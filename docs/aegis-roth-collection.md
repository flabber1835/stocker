# Independent Roth market continuity

The [review copy protocol](aegis-roth-retention.md) separates preservation
of original observations from normal pending and published frames.

These acquisition checks extend [held support](aegis-roth-support.md).
They confer no account, funding or trading authority. Existing published
frames, price domains, strategy rules, ownership and NAS receipts stay
unchanged. The guest still uses the same restricted public and Alpaca
market and stock-directory origins.

## Admission before a native capture

* Check the new active inventory against the preceding native catalog.
  Verify disappearances individually by the exact prior UUID on the stock
  directory endpoint. Accept inactive listings or a confirmed OTC move.
  A missing response, active listed asset, ambiguous identity or excessive
  churn requires a fresh directory read or operator review. Never carry a
  stale eligibility decision through a gap. The normal event and ownership
  checks still apply to holdings, pending entries and prior leaders.
* The optional, separately reviewed issuer input is the existing private
  `issuer-reference.json` cache file, bounded at 10 MiB. Supply it only to
  the collection transaction. Validate the canonical payload, observation
  time, hashes and retained identity anchors before use. Carry valid prior
  evidence from the preceding context if available, without redating it.
  The existing context/5 schema carries the verified snapshot and digest.
  For a new reviewed file after a gap, find the last issuer evidence in
  the restored contexts. Enforce its quarantines, reserved issuers and
  observation time even after expiry. Historical evidence constrains
  replacements but cannot renew a stale filing. Repeat this check during
  offline advancement, including for frames collected ahead of replay.
  A stale or missing source cannot establish an issuer link. Publish its
  status and counts for conflicts and unresolved listings, including the
  twenty-session review window. Check a name reaching ranking eligibility
  before sealing a normal pending frame, so better dated evidence can
  still be supplied. Never synthesize a CIK from a ticker or transmit a
  personal contact to a new service.
* Fetch the prior session alongside current raw and split-adjusted SIP
  bars. Compare economically continuous prices against the prior native
  mark and the reported split factor. For held names also check the
  dividend-adjusted pair on days without a reported distribution. Keep
  the existing independent proof for reported dividends and the separate
  terms for confirmed structural events. Never infer an event from the
  size of the price move. Contradictions stop admission. A genuine price
  move in agreement across domains remains valid. This checks independent
  price representations from one provider. Consistent omissions in every
  representation still need separate external evidence.
* Additional adjacent bars and inactive-directory queries are acquisition
  checks only. The immutable native payload remains compatible with the
  existing detached replay. Optional public labels are a separate,
  bounded display cache keyed by listing UUID and containing ticker and
  name. Bind that cache to the captured frame and its own digest. A missing
  label cannot change a strategy decision or prevent a market close.

## Delayed replay and operator response

For the directory and individual listing checks require one unambiguous
HTTP length or a complete chunked body, without range or continuation
headers. A correctly framed omission of a previously unknown name still
cannot be inferred without an independent source.

Keep one serialized writer. Preserve a complete pending day before
replay. When another exchange close is already due, prioritize saving the
new day's native inputs, using the validated pending predecessor's catalog
and a broader supplement if the strategy has not yet advanced. Only the
guest's XNYS calendar and New York capture date can authorize acquisition.
Bind each additional pending frame to its predecessor's market digest.
Check the actual committed day pin before consuming it. Never skip a day,
rewrite a pending observation or borrow future knowledge to fill a gap.
Leave full strategy checks to the ordinary offline replay when a predecessor
is pending. No queued observation is a decision or NAS acknowledgement.
Even without intermediate strategy state, check the current quote's raw
and signal closes for every positive-volume security, including changes
of symbol and newly eligible names. The existing verified context format
limits one supplement to 256 dividend names and 100 lookup codes. If
the delayed replay needs more, report the limit, recover the predecessor
and retry with the exact tracked list on the same New York day. Never
truncate or mutate the published format to fit a broader universe.

Advance at most two adjacent sessions per invocation, allowing time for
the second replay only within the task budget. A further pending backlog
is retained for the next invocation. Verify the configured seed even when
the current selection is several days beyond it. Keep the original seal
and predecessor checks. `collection.json` records the selected pins, the
latest preserved capture date and aggregate warnings. Unknown counts
are distinct from zero. Compare capture, selection and the latest verified
NAS publication separately.

If the market deadline is missed, inspect those three dates before the
last scheduled slot. Retry transient source failures on the same New
York date. Preserve any pending files and the verified generation if
replay, evidence or publication fails. If a prior native observation is
missing or damaged, stop, compare the independent NAS generation and
local capture against the dated digest, and recover only matching
original evidence under review. Escalate a gap without such evidence
for a separately reviewed recovery decision. Do not recapture a past
date, advance the pointer manually or enable trading.
