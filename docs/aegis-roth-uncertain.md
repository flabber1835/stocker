# 5.42 · Compare an invested restore with one missing buy response

The [5.71 disarmed extension](aegis-roth-defensive-recovery.md) also
covers a single missing BIL response following the complete confirmed
stock-sale stage of a versioned defensive rotation. For this case only
the sale prefix replaces the earlier purchase requirement. Preserve
any pre-existing BIL shares in the hypothetical inventory. Both the
original and restored journal remain stopped and the order stays UNKNOWN.

A restored journal is permanently fenced. Test the special case in which
the other orders have filled and the final purchase has a durable
possible-send marker but no response. Its time is a lower bound. A
process failure may have prevented the actual handoff timestamp from
committing. The marker cannot prove delivery. Never interpret an absent
reply as proof the request was not sent. A failed or incomplete comparison
is a hold. Even a fully supported candidate is only a finding for review.

Restrict this procedure to the isolated disposable compound execution
fixture. Preserve the rules for sending and all recovery fences.
The procedure cannot receive an order adapter, record
or confirm a fill, modify a balance, change a stop or submit a request.
It cannot certify an opening. Ordinary recovery must still refuse an
unresolved intent. Do not claim coverage for transmissions other than
the explicit lost final buy, partial fills, a real connection or a
signed-out host.

Require an exact cold restore, original durable lost-response stop,
matching current checkpoint, matching plan and terminal prefix with at
least one verified purchase. Verify the last purchase has no receipt or
observation, no cancellation or retirement, a valid client ID, one
recorded attempt and an eligible timestamp. Refuse to infer another
stage. Bind the active source, checkpoint, market and ledger before
and after the two reads. Check time bounds again at return. Reject a
changed or missing pin and any unexpected confirmation.

Use the existing paired all-status sweeps and private synthetic account
snapshot rules, no open orders, commitments or unexplained transfers.
Match every previously filled order, activity, fee and fill as in the
ordinary re-entry comparison. For a possible final purchase require the
same complete order on both sweeps, explicit matching account and client,
broker identity, creation and submission times, a verified final fill
inside the original session following the last durable marker and exact
component and principal evidence. Compute a hypothetical inventory only
in memory. Independently compare all holdings, cash and buying power.
Reject empty results, ambiguity, disappearance, stale evidence, mismatched
components, partial or canceled orders and any unexpected activity.
Return only a fixed held result. A consistent candidate keeps the
original UNKNOWN and stop. Never write an assumed outcome to the journal.

Use read-only SQL transactions on both sides for this comparison.
Read-only probes keep the advisory lock and reread the pinned journal
without requesting row updates. All ordinary writers still lock original
intents for update. A stop must remain possible throughout the probe.
Recheck the independent tip after the final clock sample for the
missing response comparison, ordinary re-entry and missed openings.
Loss or replacement of the tip rolls back any tentative confirmation
or no-order record and leaves the account held. A trusted
local monotonic time source is required by any eventual integration.
Raw activity collection admits events through response receipt. It does
not certify the portfolio. At reconciliation any supplied FILL creation
time must fall between the reported execution and the first observation,
including sub-microsecond precision. If supplied,
require executed activity status and an order status consistent with
the full or partial fill. Missing optional fields remain supported.
These are conservative local restrictions on synthetic inputs.

Cover a timeout after the final simulated handoff, independent cold restore,
both sweeps and no further orders or evidence writes, repeated comparison,
substituted source, timing and component failures, and control cases for
a missing attempt and a partial. The real adapter, lots, activity pages,
account binding, authority to accept the resolution and startup rehearsal
are outside this isolated comparison.
