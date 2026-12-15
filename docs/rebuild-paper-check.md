# Compare a proposed RC1 opening with the dedicated PAPER account

Use the isolated planning journal with a published native close. Prepare a
private UTF-8 JSON file from reviewed account evidence using the Account
schema in `rebuild/stocker_batch/rc1_targets.py`. Give the dedicated account
UUID, next exchange session, prior_equity and cash in decimal strings.
Map ticker to UUID in assets for every decision ticker plus BIL. In
balances include all positive holdings in decimal shares. In quotes supply
the independent decimal opening marks needed for a resize. Empty balances
mean a verified flat account. Never use simulator cash as a broker receipt.

```bash
python -B -m stocker_batch.rc1_paper_check "$SESSION" "$INPUT"
python -B -m stocker_batch.rc1_paper_check "$SESSION" "$INPUT" --observe
```

SESSION is the decision close. The first form never reads credentials. The
second adds read-only checks for the dedicated Cloud PAPER binding during
the following exchange day. Compare the prior equity, cash and all positions
by symbol, ID and exact shares. Require an active account without open orders,
blocked trading or unexplained activity. For this pre-trade check any activity
requires separate reconciliation. Check the identity and tradability of
every listed asset, then repeat the account observation. Refuse if the
publication changes during observation. Quotes remain operator evidence.
This comparison cannot guarantee atomic broker observations or fill prices.

The report contains the proposal digest, planned trades, spendable cash
and the shortfall before any proceeds. It never authorizes the shortfall,
creates a journal entry, approves a proposal, submits orders or schedules
a run. Store it privately. A discrepancy requires investigation. The
operational loader continues to reject rehearsal previews. Actual receipts
and settlement still require the separate reconciliation process.
