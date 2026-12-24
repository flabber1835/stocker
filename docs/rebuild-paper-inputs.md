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
and no activity for the opening day except independently reconciled
[delayed regulatory fees](rebuild-automatic-paper.md#delayed-regulatory-charges).
Require active, tradable, fractionable
US equities. Match every Core ticker and broker UUID to the dated decision
using the existing proposal checks, including reviewed changes of UUID.
BIL has no strategy UUID. Include its current PAPER asset ID in the preview
and require the automation caller to compare it with an independent pin.
Never use simulated balances, buying power or anticipated proceeds as cash.

For a resize (including a warmed formation or migration), a new entry or
any fractional purchase history, wait for the first regular minute to
complete. Set `price_session` to the preceding close.
Derive all marks in the verified publication snapshot. Match each stock,
including inherited exits, by dated asset ID and symbol. Only an inherited
full exit missing from the history panel may use the same capture's
[separate formation mark](rebuild-migration.md#inherited-stocks-outside-the-ranking-history).
Require that day's
positive raw close and positive volume, plus the panel's raw BIL close.
Bind `prior-close-v1`, the date, capture digest and full price set to the
proposal. Refuse incomplete evidence, changed prices or unexplained position
changes. Never switch sources after a failure. The existing account,
activity, clock, order and share checks still apply. Prior closes size the
plan only. Actual sale receipts and posted cash determine available dollars.

Only omit prices on ordinary days with no resize, entries or fractional
history. Even a zero remaining budget needs a price session when the
prior decision carried that budget forward. Retain
historical approval loading, receipt lookup and reconciliation. Block new
submissions from an older untagged resize until reviewed. Supervised recovery and
reductions-only plans reject a price session and retain their separate
opening SIP checks.
The simulator and later alignment report continue to use opening marks.

## Prepare an ordinary supervised continuation

Use the same dedicated PAPER binding, journal and planning settings as
the supervised terminal. Keep opening automation off during manual review.
Use absolute paths in private directories (0700). Prepare a private
`$PINS` JSON file (0600) with exactly three fields, `paper`, `shadow` and
`bill`, containing the independently reviewed PAPER account, shadow account
and BIL asset UUIDs. This file grants no trading permission. Choose a
new `$INPUT` filename. Set `$CLOSE` to the previous exchange session in
YYYY-MM-DD format. Run from 09:31 until just before 09:45 New York time.

```bash
python -B -m stocker_batch.rc1_continuation_input "$CLOSE" "$PINS" "$INPUT"
python -B -m stocker_batch.rc1_paper_check "$CLOSE" "$INPUT" --observe
```

Proceed to the second command only after a `prepared` result. The builder
takes the PAPER account lock and reads the journals without writing them.
It checks the immediately preceding verified opening, reconciles receipts
and account activity, and reconstructs outstanding budgets from the journal.
It writes only a new 0600 input file, omitting the account ID. Never type
in missing budgets or reuse a file after a blocked check. Resolve any hold,
gap or existing approval separately.

Compare both preview digests and review the proposed orders privately.
Neither command approves or submits orders. A separately confirmed
[supervised approval](rebuild-paper-check.md) rechecks the evidence and
exact funding history under the account lock. Keep first openings,
migrations, recoveries and reductions on their own reviewed paths.
