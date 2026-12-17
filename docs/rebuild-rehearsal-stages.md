# RC1 rehearsal stages

Keep the [completed-session rehearsal](rebuild-trading-day.md#completed-session-rehearsal)
and [offline replay](rebuild-local-replay.md) on one preparation path.
The caller holds the rehearsal lock throughout. Inside each preparation
transaction, validate the offline journal, predecessor, review, original
observations and current panel as applicable. Return one of three outcomes.

| Outcome | Next step |
| --- | --- |
| Inventory needed | Only an online rehearsal may observe today's inventory. End the transaction before lookup, then repeat preparation and its checks once. |
| Prepared opening | Carry the prior plan digest and exact price and action observations together. Run the simulated opening only after preparation commits. |
| Already published | Reuse the publication. Skip simulated execution and panel collection. |

Keep listing continuity checks separate from writing quotes and action
evidence. Load the prior panel only when needed for a cash deal, re-entry
or terminal leader check. Reuse it only inside that preparation transaction.
Keep the existing eligibility, identity, split, rename and price checks.

An interrupted opening must still match its saved evidence before resuming.
An unresolved opening blocks collection. Keep collection and projection in
one transaction after the simulator commits. These outcomes are private to
the process and change no stored format or command result.
