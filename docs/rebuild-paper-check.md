# Compare a proposed RC1 opening with the dedicated PAPER account

Use the isolated planning journal with a published native close. Prepare a
private UTF-8 JSON file from reviewed account evidence using the Account
schema in `rebuild/stocker_batch/rc1_targets.py`. Give the dedicated account
UUID, next exchange session, prior_equity and cash in decimal strings.
Map ticker to UUID in assets for every decision ticker plus BIL. In
balances include all positive holdings in decimal shares. For ordinary
continuations use the [generated input](rebuild-paper-inputs.md) and
`--observe`. Resizes, new entries and any carried fractional history require
complete prior-close quotes and `price_session`. Supervised repairs keep the
[separate opening price rules](rebuild-recovery-prices.md). Empty balances
mean a verified flat account. Never use simulator cash as a broker receipt.

Closing equity can include the product of a nine-place share quantity and
a nine-place price. Preserve up to 18 fractional digits and the existing
11 whole digits for positive, finite equity supplied as a decimal string.
Require exact agreement between Alpaca's `last_equity`, the reviewed
`prior_equity` and any migration inventory. Never round a discrepancy away.
Share and quote limits, posted cash checks and order sizing remain unchanged.

```bash
python -B -m stocker_batch.rc1_paper_check "$SESSION" "$INPUT"
python -B -m stocker_batch.rc1_paper_check "$SESSION" "$INPUT" --observe
```

SESSION is the decision close. The first form never reads credentials. The
second adds read-only checks for the dedicated Cloud PAPER binding during
the following exchange day. Compare the prior equity, cash and all positions
by symbol, ID and exact shares. Require an active account without open orders,
blocked trading or unexplained activity. For this pre-trade check any activity
requires separate reconciliation. The [supervised opening cash review](rebuild-opening-cash.md)
can prove a supported payment already included in the balance. Check the identity and tradability of
every listed asset, then repeat the account observation. Refuse if the
publication changes during observation. Untagged quotes remain operator evidence.
This comparison cannot guarantee atomic broker observations or fill prices.

The report contains the proposal digest, planned trades, spendable cash
and the shortfall before any proceeds. It never authorizes the shortfall,
creates a journal entry, approves a proposal, submits orders or schedules
a run. Store it privately. A discrepancy requires investigation. The
operational loader continues to reject rehearsal previews. Actual receipts
and settlement still require the separate reconciliation process.

## Review a supervised opening

Review the preview digest privately before requesting a supervised PAPER
opening. Bind the exact account evidence, proposed legs, their order and
the published decision to that digest. An operator may omit the native
account UUID from the input for an observed preview. Resolve it only from
the independently configured PAPER binding. Never infer an account from
a broker response. An explicit identity must match the binding.

At review time, require the next exchange session and the same dedicated
account. Rebuild the preview from the latest verified publication, compare
its digest with the operator's selection, observe the account and assets
again, and re-read the publication. A changed decision or account requires
a fresh review. Use one client for the entire observation. Never spend
unposted proceeds. This check alone cannot approve, persist or submit an
order. Rehearsal previews remain ineligible for the normal loader.

## Record a supervised approval

Use the dedicated PAPER database as both journal and approval coordinator,
as provisioned for RC1. Take the account lock and use the existing dispute
lock. Reject an uninitialized journal, another account, existing unbound
work, unresolved intents and a disputed session. Never use the planning
database for an approval. Run the fresh review before recording anything.

Create a separate, versioned supervised plan tied to the closing date and
reviewed preview digest. In one synchronous transaction pin the account,
the exact proposal, the ordered legs and the existing coordinator approval.
A retry with the same evidence returns the same approval. Conflicting
evidence records a dispute and cannot replace an approval. Never repair
an incomplete approval from a new observation. The scheduled loader must
reject both previews and supervised plans. Saving an approval makes no
broker submission and starts no automation.

## Check an interrupted opening

Before continuing a supervised batch, require a fresh observation of the
dedicated account. The only admissible changes since review are already
confirmed fills from this approval. Use the existing account, approval,
claim and receipt checks. The completed trades must form an uninterrupted
prefix of the actual execution order, with sales in symbol order followed
by purchases in proposal order. Recompute cash and holdings from the
approved starting point, matching every fill and the exact retained shares.
Reject missing or extra activity, incomplete orders, orphaned claims and
unexplained differences. No expected sale proceeds count as available cash.

This read-only check cannot resolve an unknown order or post a statement.
Full reconciliation still requires every intended trade or the original
no-trade receipt and the independent cash review. A stop after one confirmed
trade must never count as a completed opening.

## Supervised PAPER opening and recovery

Use the same provisioned PAPER journal and coordinator under the existing
account lock. Select the approval by the pinned account, opening session
and exact reviewed preview digest. Reload and verify the saved terms.
Before dispatch, reject a dispute or outstanding order and require the
approved publication to remain current. Recheck positions, posted cash,
fills, prior equity and listing identities. Repeat the observation around
the asset checks. Never use the opening observation to change the plan.

Allow new submissions only in the first 15 minutes of the exchange's
regular session except for the [separately timed first PAPER handover](rebuild-migration.md#local-exception-for-a-missed-first-opening).
Measure the remaining time before making provider calls
and pass the monotonic deadline through the existing execution path. Its
market clock, cash, position, per-order checks and durable claims still
apply. A completed batch needs an independent check of every receipt
against observed activity and balances. Keep that evidence separate from
the final account statement and the planning journal.

Recovery is a separate operation. Require exactly one matching UNKNOWN
intent and look up its original client order ID, including after the
opening window. Recovery cannot submit, retry a missing order or start
the next trade. An inconclusive lookup stays UNKNOWN. A later continuation
requires the full opening checks again. No timer selects this path.

## Operator commands

Run only after separate owner authorization for supervised PAPER, from
a private interactive terminal with the dedicated bindings injected in
memory. Keep scheduled execution off. Configure the planning database
separately. The PAPER journal and coordinator must select the same
dedicated database. Never enter credentials or account IDs in commands.

After reviewing an observed preview, use the module
`python -B -m stocker_batch.rc1_manual` with one of these argument lists.
For approval, use the same reviewed account input without its account
UUID. Use the opening date for the other steps.

| Arguments | Effect |
| --- | --- |
| `approve CLOSE ACCOUNT_FILE` | Recheck the reviewed proposal and record approval only |
| `open OPENING` | Run the approved batch once and check the resulting receipts |
| `recover OPENING` | Look up one outstanding order without submitting |
| `verify OPENING` | Compare all completed receipts with observed activity and holdings |

At the prompt type the uppercase action, a space and the reviewed 64-digit
hexadecimal preview digest. A redirected input stream cannot confirm.
Only `open` can submit PAPER orders. Stop on any unresolved result.
If a connection fails during execution, inspect the dedicated journal,
recover the original order if necessary and verify before continuing.
A verified opening does not authorize a subsequent opening or certify
unattended use. A separate statement reconciliation is still required.

If orders were processed and the final account check is inconclusive,
report the opening as UNKNOWN. Keep confirmed receipts intact. Use
`verify` for delayed account evidence and `recover` only for a specific
unresolved intent. A failed verification does not prove an order failed.
