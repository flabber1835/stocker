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

Use one two-minute elapsed budget for the read-only verification and the
existing per-request timeout and pacing rules. Do not begin another request
when less than a full timeout remains. Discard late results and release the
transaction locks on failure. Keep the deadline and request count scoped to
this invocation. A slow or incomplete history remains unverified.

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
