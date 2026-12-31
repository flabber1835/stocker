# Release 5.15 | Roth openings using the Aegis Max PAPER price basis

The owner selected the existing Max PAPER execution approach for the held
Roth installation. This supersedes the latest-quote requirements in 5.7
and 5.11–5.14. It does not authorize LIVE, a mandate, a new data feed, an
order, a delayed substitute for a current quote or another opening attempt.

## Prior close and fresh inventory

Use the same prior-close-v1 convention as stocker_batch.aegis_paper. Use
the exact sealed projection and verified lineage. Require one positive raw
close per asset, the matching symbol, UUID and closing session, including
BIL. Carry Decimal text across processes without floating point conversion.
Pin the close prices in the immutable plan. Freshness belongs to the account,
inventory, asset eligibility, clock and posting evidence. A close has its
own date. Never relabel a close as a fresh execution price. Keep the XNYS
calendar, regular opening interval, two-second opening observation checks
and post-sale refresh. Refuse stale observations and changed identities.
Keep the account reader on the fixed Trading API GET allowlist, with no
latest price requests, SIP, IEX or delayed fallback. Preserve the historical
daily collector and account-history session P&L. Record verified mark count,
not quote count. A prior-version cache or opening witness cannot satisfy
this version. Record missed windows for review without any late trading.

## Orders, funding and recovery

Prepare fractional DAY market buys by dollar notional and sales by share
quantity. Preserve deterministic ordering, headroom, cent rounding,
long-only 1x limits, commitments, cash and buying-power checks and the cap
on gross allocations valued at the close. A price gap changes the shares
received on a dollar buy. A prior close is neither an executable limit nor
a measure of order slippage. Do not stop just because a fill differs from
the previous close. Reconcile actual quantities, amounts, commissions and
net sales. Never spend hypothetical sales. Under the existing permitted
simulation only, require every sale and its net credit to post before
funding purchases. An underfunded group stays held. Preserve UNKNOWN,
original IDs, no duplicate submission and the stop across recovery. Keep
the historic programs and their offline recovery inputs available. No
active account journal exists to migrate. The rehearsal uses an isolated
synthetic peer with no live write channel. No read grants trading authority.

## Offline incident resolution and operator checks

Under the locked binding, allow explicit retirement only of untouched
requests in the original group on an interrupted synthetic opening.
Require a persistent stop and the original plan, no delivery marker, no
broker observation or conflicting incident for a retired request, and
terminal evidence for every attempted request. Retire the whole unsent
suffix atomically. Preserve the distinction from a broker rejection or
cancellation, verify the actual resulting positions and cash, and carry
the evidence through capture and fenced restore. Never infer non-delivery
from a missing lookup. Never resume the old stage or unfreeze the binding.
Conflicts, partial or ambiguous delivery still require investigation.

Report missing transfer fields distinctly from an actual pending transfer.
An offline check can explain unknown funding, never convert missing values
to zero or implicitly grant spending power. Provide a redacted operator
list of live blockers independent of session performance or drill success.
No authority, credential, account identifier or balance in diagnostics.

## Held upgrade

Keep the exact deployed 5.4, 5.5, 5.9 and 5.11 packages, private files,
credentials, historical receipts and original 5.10 claim. Stage the merged
5.15 worker separately under AegisMaxRoth515 with a separate private
directory. Verify both task definitions, dependency digests, boot proof,
service SID, original holds and prior archive checkpoint. Honor existing
stops in both versions. Serialize and drain only the existing Session job,
update its action under the same limited AegisSvc account and retain the
startup and five-minute triggers. Require a new regular exit, matched
session receipt, fresh drill and independent authenticated NAS readback,
including the previous checkpoint. On failure restore the exact 5.11
Session definition, preserve all evidence and report rollback status.
Never recreate Opening or change the five support schedules. Installation
and observation health are separate from funding and live readiness.

## Qualification

Use offline tests for a missing, stale, mismatched or ambiguous mark,
attempts to fetch quotes, quote-free opening evidence and account drift.
Test overnight gaps in both directions, insufficient net sales, partial
fills, conflicts, restart, archive restore, clock and funding failures.
Prove the installed identity, stop continuity, rejected package changes,
rollback and NAS verification with synthetic fixtures before installation.
Keep all economic changes outside Wealth Core, its controller and the
historical backtest.
