# Testudo opening settlement rehearsal

Run the rehearsal only with offline observations, a qualified Testudo proposal
and its separately reviewed digest. The digest identifies the entire opening.
Every simulated command is identified by that digest and its sequence number.
The model has no transport, credential reader, scheduler or authority to trade.

1. Compare the entire starting account with the verified observation. For
   each step retain the original account terms and all already posted activity.
2. Allow one outstanding command at a time, sales first. The durable caller
   saves the claim before handing a new instruction to the simulated broker.
   Absence of a response, partial executions, stale account evidence and
   unresolved discrepancies never release a second command. Reconcile by
   the original identity and require evidence of a full fill. A terminal
   shortfall requires review. Do not replace the original instruction.
3. Rebuild the sold prefix from the approved terms, broker activity, matched
   fill receipts and observed inventory. Freeze buying power at this boundary.
   Derive actual purchases with the same posted-funding calculation used by
   the execution preview. A band adjustment spends only the verified increase.
   Each purchase must fit current cash and power. No affordable buys is a
   valid completion, including a rebalance leaving dust.
4. Reconcile the entire opening against independent cash, holdings, activity
   and order IDs. Carry only remaining ordinary purchase budgets using the
   existing ownership rules. The band has no future claim against old cash.
   A completed receipt is immutable. Changed activity or a different budget
   requires investigation.

The caller supplies a snapshot from a complete session page with no open
orders when advancing. The receipt verifier checks every execution against
that independent page, which must carry the simulated command identifier
and matched broker order ID for each fill. It accepts neither forecast credits nor a second
record of the same posting. Purchase evidence has the same cent tolerance
as other approved fractional fills. The rehearsal cannot grant PAPER
permission, write a PAPER approval or place an order.
