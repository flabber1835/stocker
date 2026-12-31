# Held Roth operator alerts through release 5.15

The [operations worker](aegis-roth-operations.md) and its local Verify
command share one PowerShell formatter. Keep the dashboard and older
observers intact. Use no additional network destination, credentials,
process, Windows event source, service or scheduled task. Do not read
an account or initiate a trade in this component.

The worker validates and commits the paired operations and Session
receipts before formatting an alert. Verify checks the installation,
ACLs, boot, selection, receipts and task independently. A missing,
invalid or overdue pair fails verification even if a prior alert exists.
Never treat a local transition as proof of a running timer. Recompute
freshness from both the sample and the committed observation, allowing
less than eight minutes, and require the current boot and exact Session
digest. The formatter uses only fixed categories and operator text.
Trading stays suspended and unbound even when the checks succeed.
The explicit stop takes precedence over ordinary diagnostics and
persists independently. A durable identity hold prevents normal
publication and requires an operator investigation.

Use the selected XNYS next session date that the guest validates against
the calendar. Interpret 09:32 inclusive through 09:45 exclusive in
New York with Windows daylight-saving rules. Record the first complete
opening observation only after stable identity, clock and complete
verified prior-close marks,
empty inventory, no orders or activities, clear reported obligations,
observed funding, an available Session report and a completed held
drill. Require the drill completion itself inside that same interval,
no more than the 70-second observer budget before the sample. A cached
pre-window drill cannot count just because the read crosses 09:32.
No stop may be present. A poll finishing outside the interval
does not witness it. Funding is still unconfirmed for execution.
Preserve a validated opening marker across later polls and boots
only for the same target and exact Shared generation. This describes
a historical read and never grants authority
for an order. After the interval, a missing witness requires review.
There is no late attempt or repeat of the separate opening rehearsal.

Keep one bounded, atomically replaced alert.json in the private
AegisSvc 5.15 operations directory. Use the prior-close-v1 basis and
reject earlier alert formats or witnesses. Write only when a category, boot,
target or witness changes. Preserve no credentials, account identifiers,
balances, holdings, broker text or raw exceptions. Verify reads the
private marker as an administrator after checking its service owner
and permissions. The worker uses the existing service-private helpers.
Do not reuse an invalid marker as a witness. Report missing NAS
readback separately from opening evidence. A verified receipt refers
only to the held drill. The account journal is absent while unbound.

Verify exposes a local, nonmonetary funding diagnosis derived offline
from the redacted observation. List missing obligation fields by name.
Report known debits, inventory, open orders, account activities and
cash versus buying-power discrepancies independently so that one issue
cannot hide another. Unread evidence stays unverified. Even a clean
observation establishes no spending authority. Include the remaining
owner release, restricted observer role, execution permission, account
binding, capital mandate, exclusive control, settlement, permission for
reusing proceeds, independent close and recovery checks. A held drill
and a verified NAS receipt do not establish any of these. The status
contains neither amounts nor account-specific identifiers.

Operators can use Verify from the reviewed installer to check current
status on demand. No desktop login, popup or external notification is
needed for a transition. The marker alone cannot detect a stopped
worker. A failed task, rejected verification or expired receipt
requires inspection, even if the separate host heartbeat is green.
