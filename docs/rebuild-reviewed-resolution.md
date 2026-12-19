# Reconcile past account evidence and proven unsent intents under review

For a pending past opening, a terminal operator may run
`python -m stocker_batch.rc1_manual resolve YYYY-MM-DD STATEMENT.json`
and explicitly confirm RESOLVE followed by the original preview digest.
The private file contains the session, preview_digest, an independent
statement reference, closing cash as a decimal string, long positions
(symbol, asset_id, qty and side), and the client ID of a proven unsent
final intent as unsent_id when applicable. Supply the original session's
account statement, never today's portfolio. No account secrets or account
identifier belong in the file.

Require the existing isolated account binding, authenticated read-only
historical activity, the exact saved approval and a matching reconciled
fill sequence. Reject UNKNOWN, working or ambiguous outcomes. A terminal
non-fill or partial execution needs the separate proof below.
A proven local deadline or authorization refusal can be excluded
only for one exact next leg, with
matching terms, no broker receipt or submission claim, a negative order
lookup and matching balances and activity. Require no open orders. No
rebroadcast or inferred fill is permitted. A quiet opening needs its
original receipt. Do not overwrite intents, verification history or claims.

Write a durable, approval-specific statement digest, activity digest and
any exact excluded receipt under the same account lock and synchronous
transaction. An exclusion is invalid if a claim reappears or the intent
changes. At review and whenever the exclusion is reused, match the client,
plan, approval, session and symbol to the proven receipt. An exit has only
the approved shares and an entry has only the approved notional. Neither
can carry a predecessor. A mismatch restores the hold in the journal,
pending session list and operations report.
Preserve the original blocked record on its date. Display all
unresolved blocked records across dates. The command grants no permission
to submit an order. An operator still needs to review any portfolio drift
before a subsequent approval, which retains all ordinary checks.

## Interruptions during a supervised opening

In the dedicated RC1 database, commit each order intent and its submission
claim together before contacting the broker. Check the deadline again after
commit. If it expired, remove only that exact claim and record the deadline
refusal in one transaction. An interruption before the initial commit leaves
no new attempt. Report a failed claim as blocked before dispatch only if
the shared connection confirms rollback and neither the intent nor the
claim exists for that order. Preserve UNKNOWN if uncertain.
An interruption after commit can leave an UNKNOWN intent
with its claim, even if the process never made the request. Only the
original order lookup can reconcile it. Absence at the broker never clears
an UNKNOWN.

After the session date has passed, the same supervised resolution can close
an interrupted opening with a proven sequence of fills and no later attempt.
Include `unattempted` in the statement as the exact ordered array of remaining
symbols, for example `["BIL"]` after a completed sale. If the next order
has a proven local refusal, include its `unsent_id` separately and list only
symbols after that refusal. Omit the array when no orders remain. Require
the saved approval, every earlier receipt and claim, complete historical
activity and matching closing balances. Require no local intent or claim
for any unattempted order and a negative broker lookup for each original
client order ID. Do not use this path to waive missing receipts for an
attempted order or to approve a different sequence.

Retain those excluded IDs with the review. Later evidence of an attempt
reopens the hold on future approvals. The closed opening cannot be resumed.
Report it as resolved with only the confirmed number of fills. Never insert
an intent, synthesize a fill or send a catch-up order during review.

### Checking a growing journal

Evaluate the approval history once per pending scan, then match unresolved
dates to supervised plans. For a review with an
`unattempted` map, look up its client order IDs in the entire claim and
intent journals. A match under a different approval or plan still reopens
the reviewed date. A present value with the wrong JSON type keeps the
date pending. An absent map or an empty object supplies no excluded IDs.
Keep the separate checks for cash, unsent and terminal receipts, and
attempts without verification. Resuming one approval excludes only that
approval from the returned dates.

During ordinary journal initialization add nonunique indexes for preflight
receipts by plan request ID, submission claims by approval ID and order
results by target session across all statuses. Each historical terminal
review must still see any receipt naming its date under a different plan.
Index both sides of that lookup so a series of reviews does not scan
the entire order table once per date. Retain the narrower unresolved
order index for recovery. All
lookups still work on existing journals without those indexes. Keep the
same locks, stored data, backup format and authorization. A pending scan
performs no schema changes and grants no migration or submission authority.

## Complete activity and separately reviewed cash

For both current observation and past resolution, use the
[Alpaca account activities pagination contract](https://docs.alpaca.markets/us/docs/account-activities).
Read the single requested date in the same default direction throughout.
After every full 100-row page, send the last activity ID as the encoded
page_token. Require a short or empty final page within 100 requests.
Missing, oversized, repeated, malformed or wrong-session pages keep the
hold. Hash all returned rows in order for the historical review.

Only past resolution accepts an optional cash_links array in the private
statement. Each entry supplies a separate review reference, the broker
activity identifier, code, signed decimal amount and claim. For example,

```json
{
  "cash_links": [{
    "reference": "distribution review 41",
    "identifier": "dividend-42",
    "code": "DIV",
    "amount": "1.25",
    "claim": {
      "action": "00000000-0000-0000-0000-000000000071",
      "symbol": "ABC",
      "payable": "2026-12-09",
      "kind": "dividend",
      "gross": "1.25"
    }
  }]
}
```

Bind the claim to the authenticated account internally. Include the links
in the statement digest. Apply the existing independent cash reconciliation
to executed USD dividend (DIV) and merger (MA) credits and linked dividend
tax debits (DIVFT or DIVNRA). Require a distinct activity for every link
and exact amounts, dates, symbols and reviewed entitlements. Fees, prior
session reversals and any other unexplained posting keep the hold.
Match all fills and positions separately, using only starting cash and
confirmed trades to fund purchases. Verify the trades first, then apply reviewed cash movements to the
proven post-trade balance and compare with actual closing cash.
This review grants no buying power and cannot authorize opening or resumption.

### Repeated manual reviews

A manual review must remember which gross payments and tax deductions
were accepted for that account on earlier dates. Save the reviewed cash
links, including an empty list for a day with no cash movements, in the
same transaction as the approval review. Retain a digest of each private
reference in place of its text. Bind the evidence to the account, date,
approval and both original digests. Never copy statement files into the
journal.

For a new cash review, check those records before saving and again under
the account lock in the saving transaction. Keep each activity ID unique
and allow one gross payment and one tax deduction per unchanged claim
across dates. A later tax debit may match a previously reviewed gross
payment. Continue to reject reversals in manual resolution. A missing,
conflicting, out-of-order or damaged prior manual review keeps a new cash
review on hold. Earlier digest-only reviews cannot prove that their cash
history was empty. They require separate review before accepting further
cash movements. Fill-only resolution remains available without cash links.

The original approved opening balance remains the starting cash each
day. Prior payments provide evidence only and never add to that balance.
This rule concerns manual statement resolution in the isolated journal.
It does not post cash or authorize any order.

## One terminal shortfall

A past opening may contain a fully filled prefix, **one** final attempted
order canceled, expired or rejected by the broker, then only unattempted
symbols. Supply its original `terminal_id` instead of `unsent_id` in the
statement. Require an existing durable terminal receipt and claim. A fresh
lookup by that client ID must agree on broker ID, terms, final state, fill
quantity and price. Reject replacement chains, filled rejections, a missing
lookup, an open order and every UNKNOWN. Recover an uncertain intent by the
existing lookup procedure first. Neither operation can submit an order.

Check the final fill activities and rounded cash impact against the actual
partial quantity. Zero execution requires zero fill activities. Confirm
the exact remaining shares, including any retained balance on a reduction.
Save a copy of the terminal receipt and bind it and the full attempted
prefix to the statement proof. A verified review leaves the original
receipt and claim intact. Report only fully completed legs as filled.
Recheck the proof, approved terms, claims and remaining suffix before
using a reviewed opening as a basis for another decision or a restore.
Reconstruct closing cash and positions from the original opening balance,
executions and reviewed cash movements. No missing approval, quiet receipt,
or unresolved attempt can provide an account baseline. A new trade needs
separate authorization against a current decision.

Store a separate nullable rc1_cash_digest on the approval. A new manual
review writes this digest together with its evidence. Losing the review
cannot make the approval look like an automatically verified opening.
Automatic verification and execution require both review fields to be
empty. The additive column is created during journal initialization.
Empty historical simulator journals remain eligible for local backup
under either prior schema. Never migrate or bind a running account here.
