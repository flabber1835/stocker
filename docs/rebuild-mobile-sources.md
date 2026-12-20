# Mobile snapshot sources

The private display reads two independent journals. Missing, stale
or inconsistent evidence makes only its own section unavailable. No reader
changes data, places orders or certifies that automation is running.

Do not read broker credentials or request provider data. Never return
account balances, broker positions or simulator balances.

* For planning, require the expected shadow owner, most recent published
  close, matching panel digest, undisputed plan and its checkpoint in one
  repeatable read. Use the same approved decision as the dashboard. Display
  all twenty Wealth Core slots in numerical order. Map the stored
  zero-based index to 1 through 20. Include the held symbol, exact share
  count, exit flag, planned entry and remaining cooldown sessions. Check
  the published cooling list before showing any empty slot. A released
  slot starts at 21 sessions and counts down with the strategy's age.
  Missing or conflicting slot evidence makes the plan unavailable. This read
  does not rerun historical simulation or rehash the rolling panel every
  five minutes. Full replay and panel verification remain independent.
* For PAPER, require the pinned, dedicated journal and no unresolved
  attempts. Check the latest five approvals against their stored proposals,
  submission ownership and outcomes. The newest approval must be verified.
  An older unused approval contributes no fills only after the journal
  proves there is no intent, claim, no-trade receipt, review or dispute
  and a later opening has passed verification. Keep checking the original
  approval and proposal. Emit only confirmed fills, with a
  stable SHA-256 identifier derived from the local order ID. Publish no
  original ID, raw evidence, account number or broker message.

Use the exchange calendar and New York time. Accept today's plan only
after close and require it from 17:10. Accept today's verified opening
only after the exchange opens and require it when the opening window
ends. On non-session days use the preceding session. An expired observation
is a failed display check, never a reason to alter trading.

During the automated opening the approval commits before final
verification. Keep fills unavailable. Report "Opening in progress" only
from minute one through the exclusive opening deadline when the current
approval, its ordered receipts and every other checked opening pass the
usual checks except for that one final verification. An unknown or
otherwise unresolved order is still an incident, even during submission.

The automated worker labels its own PostgreSQL session in the approval
transaction with an opaque digest of the reviewed preview. Restore the
prior label on exit. The read-only monitor requires that exact label on
another backend of the same role and database holding the exclusive
account lock. Neither an approval, a running timer nor the lock alone
proves progress. This evidence grants no trading authority.

Verification can finish during a monitor poll. The newest approval can
then have a verification time later than the poll start, or the worker
can release its lock while the reader still sees the unfinished approval.
For those two cases during the opening window, allow one fresh read of
the PAPER journal after every other check passes. Require the same
approval, fully verified by the new read time. A missing worker alone
never excuses incomplete work. Keep the original observation time and
90-second limit. Never retry a dispute, unknown outcome or stale input.
