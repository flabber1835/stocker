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
ratio from the dated action screen. A split may repeat the same ticker in
`new_symbol`. Do not infer continuity from a ticker alias, conflicting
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
