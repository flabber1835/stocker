# Offline Roth transfer suspension study

Compare synthetic histories only. Leave the [transfer policy](aegis-roth-continuous.md),
inventory, dispatch, approvals and production holds unchanged. No consumer may
use this result to trade, move money or clear a stop. Every outcome remains held.

Start with positive settled cash, no positions and no activity. Require fresh
explicit owner confirmation of the exact account, mandate, epoch, opening plan
and settled amount. The owner controls all external movements, has no automatic
or pending transfers and agrees to wait for acknowledged suspension before
initiating any. Require confirmation by the first read and less than five
minutes old through the check. Ordinary checkpoints need no renewed approval.

For each checkpoint require two matching synthetic observations in UTC within
two seconds, resolved orders, no transfer plans, no outstanding commitments and
exact equality of cash, buying power and independently established settled cash.
Compare the entire ordered activity interval with a separate synthetic ledger.
Use positive USD cents with direction given by the activity type. Apply each
unique execution, dividend or fee once, checking each intermediate balance.
This narrow study excludes unsettled trading and does not validate market
terms, order execution, settlement sources or positions after formation.

For an observing history, `explicit_zero` describes only the final pair.
Both reads reported zero in both directions. Earlier pairs may have relied
on the agreement when both amounts were unavailable. A final pair with
both amounts unavailable reports `agreement`. Stop on partial visibility,
any reported pending transfer, mismatched reads, unknown activity or broken
continuity.
A transfer requires its own earlier suspension acknowledgement with all orders
resolved. While suspended, model one deposit or withdrawal initiated after
that acknowledgement and subsequently posted and reconciled. Stay suspended
until fresh owner approval of the revised balance in a new, unused epoch.
A separate operator stop or an invalid record ends the history.

Replay at most 512 records, each with at most 100 activities. Require consecutive
sequence numbers and adjacent coverage intervals through the last fresh pair.
Each record names the preceding digest. Compare the tip with a separately
retained expected digest on every evaluation, including a restart from detached
records. Retention before moving on, an independent latest reference, complete
coverage and the truth of the owner's statements are simulated assumptions.
This module provides no persistence, independent witness or authority.

Test the indistinguishable cases explicitly. An invisible deposit or withdrawal
can have the same observable history as no transfer. The conditional result is
identical, even after replay. A later stop cannot undo an earlier purchase.
