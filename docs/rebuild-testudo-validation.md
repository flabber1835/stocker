# Integrated Testudo opening rehearsal

Use an isolated PAPER execution journal and an independently bound PAPER
client. The research database and the running rebuild's execution journal
stay separate. Supply a qualified Testudo close, issuer and listing links,
current opening events and a pinned account observation. The caller must
verify that the strategy inputs came from its accepted research checkpoint.
An after-close estimate cannot validate a future opening. Native account
observations must belong to the target exchange date.

The adapter opens a new read-only PostgreSQL transaction, tries the account
and dispute locks without waiting, and releases them on return or failure.
It refuses a simulator, a research journal, an active transaction, a busy
writer or conflicting account evidence. Check the existing account binding
before attempting the lock and again after taking it. It never creates database objects,
writes approvals, stores preflights, claims orders or submits to Alpaca.

Apply a one-second PostgreSQL lock timeout and a ten-second statement
timeout inside this read-only transaction. Preserve stricter existing
limits and restore the connection's original settings on exit. Either
timeout aborts the check and releases its transaction locks.

Use one two-minute acceptance budget for the complete result. In-flight
work may finish later. Do not begin another request when less than a full
request timeout remains. Keep the existing pacing and request limits.
Discard late results and scope the deadline and request count to this
invocation. A slow or incomplete history remains unverified.

* A first allocation must prove an empty account. A continuation must pin
  both the prior approval and its exact Testudo proposal digest. In either
  case, use the verified inventory, prior exposure and unlevered buying power
  for the fractional preview. Calculate spendable purchase amounts now only
  when there are no sales. A null funding result means sales are required.
  For a pure exit with no purchases or band deficits the sale is the last
  step and there is no further funding stage.
* When a mixed or band opening has a separately approved and fully posted
  sale prefix, recheck its receipt and exact proposal digest under a fresh
  lock before calculating the remaining buy amounts. Reject any outstanding
  receipt, changed terms or prior funding. Never forecast sale proceeds.

The result contains private diagnostics only. It has no submission authority
and is never a substitute for a fresh check at execution. Neither path
schedules an opening or enables trading.
