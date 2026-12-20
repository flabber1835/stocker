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
Require matching observations around the asset
reads, including exact long share balances and asset IDs, no open orders
and no activity for the opening day. Require active, tradable, fractionable
US equities. Match every Core ticker and broker UUID to the dated decision
using the existing proposal checks, including reviewed changes of UUID.
BIL has no strategy UUID. Include its current PAPER asset ID in the preview
and require the automation caller to compare it with an independent pin.
Never use simulated balances, buying power or anticipated proceeds as cash.

For a resize, including a warmed formation or migration, wait for the same
first regular minute to complete. Set `price_session` to the preceding close.
Derive all marks in the verified publication snapshot. Match each stock,
including inherited exits, by dated asset ID and symbol. Require that day's
positive raw close and positive volume, plus the panel's raw BIL close.
Bind `prior-close-v1`, the date, capture digest and full price set to the
proposal. Refuse incomplete evidence, changed prices or unexplained position
changes. Never switch sources after a failure. The existing account,
activity, clock, order and share checks still apply. Prior closes size the
plan only. Actual sale receipts and posted cash determine available dollars.

An ordinary unchanged-exposure opening needs no price set. A new resize
cannot omit its price session, including when supplied manually. Retain
historical approval loading, receipt lookup and reconciliation. Block new
submissions from an older untagged resize until reviewed. Supervised recovery and
reductions-only plans reject a price session and retain their separate
opening SIP checks.
The simulator and later alignment report continue to use opening marks.

Return the Account and preview digest in memory only. This helper has no
command, schedule, approval or submission authority. It cannot rebuild
an existing approval after an interruption. Existing approval checks,
per-order cash and position limits, and UNKNOWN recovery remain separate.
