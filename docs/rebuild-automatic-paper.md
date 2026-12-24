# Automated RC1 PAPER opening

The owner can separately authorize unattended continuation of a dedicated PAPER
journal after a supervised opening. The first approval and first opening remain
manual. Without that verified predecessor there is no automated submission.
An operator reviewing a skipped session or an exception must reconcile and
supervise a new clean opening before resuming. The generic PAPER timer, the
simulator and the data collector have no role in this authorization.

Run once under the existing exclusive account lock. Bind authority to specific
PAPER, shadow and BIL identities and a finite session range. Use the exchange
clock and only the current opening, from one minute after the regular open to
the existing fifteen-minute cutoff. There is no request to trade a historical
date. Recheck the authority before saving, before opening and at each POST.
Removing authority cannot recall an order already handed to the transport.

The automated opener tries the account lock once without waiting. If another
worker or a snapshot holds it, report `RC1_OPENING_BUSY` and alert before
the opening callback or any broker request. Leave existing work intact.
No retry or second opener is authorized. Manual operations retain their
blocking lock. The [backup schedule](rebuild-local-backups.md) reserves
the opening window on days covered by the active policy.

Require the preceding trading session's verified approval to match the same
shadow publication and reconstruct its completed receipts against fresh broker
activities, positions, asset identities and cash. Require a no-trade receipt on
a quiet day. Unexplained money, activity on intervening dates, unchanged but
unverified approvals, stale data, disputes and incomplete receipts require
operator review. Generate the new signed-off proposal only from the published
close and a fresh account read. Independently recheck the exact proposal and
reuse the supervised execution, long-only, cash, claim and verification rules.

### Delayed regulatory charges

The only automatic exception for new non-trade activity is a broker-confirmed
regulatory debit on the immediately preceding verified session. The broker
can return a fee under its UTC creation date while reporting the execution
date in the row. Read each calendar date through the new opening, including
weekends. Require the exact posting date, trade date, executed USD FEE,
recognized regulatory subtype, negative cents, unique ID and full row digest.
Require prior reconciled fills, including a sale for REG and TAF. Never infer
amounts from descriptions, estimated rates or a balance difference.

Reprove the previous receipts, unchanged positions and pre-fee cash. The
observed cash must equal that cash plus exactly the signed charges. Bind
the proof in the new approval's cash review. Keep the prior receipt immutable.
Verify all postings again at approval, execution, verification and subsequent
continuation. A fee already in the opening balance has no further cash effect.
Reject duplicate, changed, missing, mixed, future or otherwise unexplained
evidence. Ordinary approvals without fees retain their original encoding.

A duplicate invocation never resumes an existing approval. An already verified
date is a no-op. After interruption, retain the durable intent and use supervised
lookup and reconciliation for any uncertain result. Never infer failure from a
timeout or generate a replacement order. This code confers no authority on a
backup, a restored database, a reboot or a fresh installation.

### Acknowledged orders within one opening

Only the guarded worker that just received and saved a matching broker ID
can wait for a working order. For accepted, new or partially filled responses,
query the original client ID after waits of 1, 2, 4 and 8 seconds at most.
For a pending-new acknowledgement give the broker four seconds before
the first lookup, then wait 3, 4 and 4 seconds at most. Both paths allow
at most four lookups and 15 seconds of scheduled waits. A filled sale
whose position has not updated can use the same
limited checks only for a single long balance between the expected and
starting shares. Contradictory positions require review. Require the same
account, original terms, broker ID and nonregressing quantity and cumulative
fill value. Keep the account lock and all existing holds.
Recheck authority and the deadline before each lookup. A poll cannot
submit an order. Continue the batch only on a reconciled fill.

Save each matching final sale response as unresolved before reading the
position. A failed position read preserves that evidence for recovery and
ends the wait. Only a successful read may establish a lagging balance.
Reject a held asset under a different ticker in either direction before
using its balance or concluding that a position is absent.

Only the narrow interim timestamp case in [order evidence](rebuild-order-evidence.md)
can consume another lookup on a mismatch. Other inconsistent evidence,
missing evidence, failed transport, terminal non-fill,
revocation or exhaustion stops the batch. Unresolved results retain their
claim and require supervised recovery. No new run polls on startup and no
manual command gains an automatic retry. The complete batch still needs
matching account balances, positions and fill activity before verification.

## Separate opt-in on a qualified Dell

The user timer for this job is separate from the ordinary shadow stage. The
command `python -IB rebuild/deploy/paper_host.py stage REVISION STATE NEW_DIRECTORY`
only renders the opening service and timer into a new private directory. It
creates no policy, grants no authority and starts nothing. The existing RC1 DB
and failure alert units must be available. The service uses the deployed venv,
the same cluster pin as the shadow, the dedicated local paper journal as its
coordinator and the dedicated PAPER market binding. No general broker URL,
session, input file or order can be supplied to the service.

Keep the timer absent until the supervised pilot, statement comparison and host
qualification succeed and the owner explicitly authorizes automation. Follow
the [trading-day contract](rebuild-trading-day.md), including independent
formation and the full economic comparison. The [October 16 decision](rebuild-trading-day.md#october-16-controller-comparison)
has been reconciled using the recorded prior state. Require the complete
[prior close](rebuild-paper-inputs.md) for a fractional resize. No real-time
SIP subscription is required for that calculation. Separately verify the account,
BIL identity, shadow identity, release and host pin. A private, single-link
0600 regular file `STATE/paper-automation.json` must contain exactly these
fields with no duplicate keys.

| Field | Required value |
| --- | --- |
| mode | Literal `RC1_PAPER_CONTINUATION_V1` |
| revision, pin | Release commit and private host digest from this stage |
| paper, shadow, bill | Canonical nonzero UUID strings for the dedicated account, shadow and BIL |
| first, last | Inclusive New York dates in YYYY-MM-DD format |

The 09:32 New York timer has no catch-up or automatic restart. Holidays are
idle. An expired or absent policy, wrong host, changed settings, unsafe database durability, missed window
or unresolved predecessor stops the session and triggers the existing failure
alert. Check the journal and use [supervised recovery](rebuild-paper-check.md)
after any interruption. To withdraw authority remove the private policy and
disable the dedicated timer. A withdrawal while dispatch is pending can leave
an UNKNOWN claim. Keep this file out of every backup. Re-provisioning requires
a fresh pin, new authorization and a supervised restart.
