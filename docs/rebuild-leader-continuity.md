# Preserve split-adjusted controller marks before advancing the panel

For a continuing, unowned prior leader, allow a single dated directional split
on its unchanged eligible listing. Use the exact provider rates and existing
open and close adjustment checks, and preserve a signal already on the correct
basis. Never generate a holding, cash movement or execution event for this.

Require one continuous identity for each such leader, except for separately
confirmed terminal exchanges. Reject gaps and duplicate terms. Before replacing
the rolling panel, reconstruct the same closing marks as projection, including
reviewed conversions and terminal prices. Every preceding leader must have a
valid closing observation. A refusal leaves the preceding panel intact.

Use the same decimal division of provider rates in the historical boundary
and daily adjustment checks. Convert only the quotient to the existing
price history format. Ratios such as 0.3 for 0.1 and 3 for 1 give the same adjustment.
Continue to compare the full, original row when verifying a repeated event.

Screen the entire interval between the last published session and today's
close. A structural event on a non-trading date cannot be assigned to
either adjacent session. Break an ordinary candidate's history at that
boundary using the historical screen. Stop before publication if a prior
leader, continuing position, queued order or reviewed transaction relies on
the affected interval. Do not carry earlier signal scaling across a break.

## Ordinary candidates after a split

Keep an unowned candidate eligible across a single on-session forward or
reverse split when the prior and current eligible listings have the same
asset UUID, ticker and exchange. Require consecutive traded closes, the
current open and close on the same adjustment basis, and one directional
ratio with a nonzero provider UUID from the dated action screen. A split
may repeat the same ticker in `new_symbol`. Do not infer continuity from
a ticker alias, conflicting
CUSIPs, a remapped identity, a gap, overlapping terms or conflicting dates.
Keep the existing refusals for duplicate splits and revised historical
evidence. An ordinary candidate that lacks sufficient price evidence
loses its history without interrupting unrelated candidates.

When the daily provider supplies literal prices in both domains, carry
the exact split ratio forward in the rolling signal scale. Preserve an
already adjusted observation without applying the split twice. Check the
same relative returns and ranking inputs as a retrospective 300-session
capture through the split and on the following close. Keep raw prices,
volume and previously published observations unchanged. Verify retained
split pairs again on replay. This rule grants no authority for held names,
queued entries, prior leaders, reviewed actions or identity changes.

At a non-session boundary compare adjacent provider prices after removing
any locally applied scale from the earlier observation for that check
only. A genuine unexplained change still invalidates the new mark.
Restart with the unscaled new observation only when the screen allows it.

## Conflicting split identities

Use the same identity check in historical formation and daily ranking.
A second party identified solely by a CUSIP also breaks continuity. Only the
listing's own prior and current CUSIPs may participate in a reviewed split.
A changed CUSIP or an extra party cannot by itself prove a continuous
price series. Break the history of an ordinary candidate and stop when
a required controller mark depends on that split. Preserve the separate
reviewed opening path for an explicitly verified identity change.
Match the reverse split provider ID, previous and current CUSIPs, ticker,
date and approved ratio to the collected row. A prepared split with the
same ratio alone cannot authorize an identifier change. Reuse the opening
event parser to compare the provider ID and listing on ordinary splits
as well, including separately collected action data.
Recheck a repeated split against the original dated evidence before
accepting that adjustment in the retained series.
An older panel can carry the exact fingerprint of a split with an
additional participant. If that row returns, stop for review even when
its fingerprint is unchanged. A retained fingerprint alone cannot
authorize the extra party. Continue to accept previously reviewed changes
between the original listing and its successor.

## Repeated split observations

An accepted split can appear in several overlapping action downloads.
Keep its provider UUID, ticker, ex-date and fingerprint of the complete original
event in the digest-protected rolling series, including for an already
adjusted price. Carry that evidence through quiet days and restarts.
Check returning IDs across all action families and tickers before
publishing a replacement panel. A different date, participant, event
type or term under the same ID requires review. A second ID for the
same retained split is also a conflict. An unchanged repeat must still
pass the historical price checks and cannot apply the adjustment twice.

When a provider window no longer includes an event, retain its proof
while the continuous series carries its adjustment. A history break
discards the local adjustment and its associated evidence. Older panels
without split records remain readable and keep their original bytes.
If an earlier local adjustment lacks its original identity, refuse to
stack another split on that scale. Apply the same check to an unexplained
historical change of adjustment basis. Never infer a missing ID from the
latest download or rewrite a published price.

A fresh handover carries the same evidence for splits that survived its
historical screen. On a retry, allow the older encoding only to match an
existing verified formation byte for byte and its original saved decision.
Never remove evidence from a new handover or retrofit an old capture.

## Complete split evidence

For a listing covered by the prepared opening, reject a newly collected
split absent from that opening, even when the price already reflects the
adjustment. A cash dividend and split for the same ticker and ex-date
break ordinary price history in both formation and daily collection.
Stop when a required mark depends on that pair, including a prepared
split or an earlier adjustment whose dividend arrives later. A cash
dividend alone leaves the split-adjusted history intact.
