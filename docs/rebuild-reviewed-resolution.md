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
fill sequence. Reject UNKNOWN, partial, rejected or ambiguous outcomes.
A deadline refusal can be excluded only for one exact next leg, with
matching terms, no broker receipt or submission claim, a negative order
lookup and matching balances and activity. Require no open orders. No
rebroadcast or inferred fill is permitted. A quiet opening needs its
original receipt. Do not overwrite intents, verification history or claims.

Write a durable, approval-specific statement digest, activity digest and
any exact excluded receipt under the same account lock and synchronous
transaction. An exclusion is invalid if a claim reappears or the intent
changes. Preserve the original blocked record on its date. Display all
unresolved blocked records across dates. The command grants no permission
to submit an order. An operator still needs to review any portfolio drift
before a subsequent approval, which retains all ordinary checks.
