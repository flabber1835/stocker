# Observed inputs for a new RC1 PAPER preview

The execution layer can build the private Account input for a new
[opening preview](rebuild-paper-check.md) during the first 15 minutes of
regular trading. The caller supplies the locked dedicated PAPER client
and the preceding close. Check the optional independent shadow account
pin, require a different PAPER account and refuse a mixed database.
Read the latest undisputed native publication, capture and checkpoint
in a read-only planning snapshot. Check the same publication again in
a fresh snapshot after the provider reads. Respect the exchange calendar,
local time, monotonic deadline and the current broker clock.

Each continuing publication must name the preceding exchange session's
publication on the same shadow account. Check the plan's parent, the
frozen input's prior request and digest, and the staged simulation's
request and digest against that row in both snapshots. Only an initial
seed with no earlier publication or staging record can omit these links.

On every account read require the configured PAPER identity, active USD
status, both blocking flags clear, matching last equity and posted cash.
This includes the account recheck before each position and activity read.
Require matching observations around the asset and price
reads, including exact long share balances and asset IDs, no open orders
and no activity for the opening day. Require active, tradable, fractionable
US equities. Match every Core ticker and broker UUID to the dated decision
using the existing proposal checks, including reviewed changes of UUID.
BIL has no strategy UUID. Include its current PAPER asset ID in the preview
and require the automation caller to compare it with an independent pin.
Never use simulated balances, buying power or anticipated proceeds as cash.

Only a resize, including a warmed formation, needs opening prices. After
the first regular minute completes, request the raw Alpaca SIP minute bar
at the exchange open for each decision symbol and BIL, with symbol mapping
disabled. Require exactly that minute, positive volume and a positive
decimal open. A delayed entitlement, missing or extra symbol, incomplete
page or ambiguous bar blocks the preview. Never substitute an earlier
price or a different feed. Actual fill prices can differ from opening marks.

Return the Account and preview digest in memory only. This helper has no
command, schedule, approval or submission authority. It cannot rebuild
an existing approval after an interruption. Existing approval checks,
per-order cash and position limits, and UNKNOWN recovery remain separate.
