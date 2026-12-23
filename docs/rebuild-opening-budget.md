# Budget the automated opening

The automatic RC1 opening has one local budget per account-lock invocation.
It covers the PAPER client's reads and submissions. It does not change the
data provider, simulator, supervised recovery or the account authorization.
Charge each transport call once, including negative lookups and failed
requests. Allow at most 512 calls, enough for a 20-stock exit, BIL entry
and four pairs of order and account reads per leg under ordinary paging.
This is a local limit, independent of the provider's limits.
At 280 calls for the immediate-fill example, four account and order
reads per leg add 168 calls. Repeated lagging sale positions can add
another 80 reads and exhaust the cap. Stop for operator review in that
case, even if the clock would allow more work.

After the last pre-order read and acquisition of the dispatch locks,
recheck permission and require one request
remaining before creating the order intent or its submission claim.
Retain the independent final permission check at submission. If a
withdrawal arrives after the claim but before the order reaches the
client, follow the [local refusal rules](rebuild-order-evidence.md).
Preserve uncertain outcomes for explicit review. The worker is serial.
The submission itself still consumes the request at the transport boundary.

A guarded opening without orders can become the basis for a later
continuation. For each new no-trade receipt, recheck the handover release
or automatic authorization and the original opening deadline after the
account read and receipt insert, immediately before commit. Roll back
the receipt if permission or time has run out. Keep the separate approval
for review. Reading an existing receipt and verifying past openings
remain independent of current submission permission.

Pace successful reads to half a second each including transport time.
Never wait between the final authority check and submission, before storing
a submission response, or after a failed read. Never retry a POST or
automatically repeat a rate-limited request.

Before starting a nonempty batch, budget eight remaining calls per sale,
seven per purchase and six for final observation. For fractional-posted-v2
also reserve the first confirmation pair and its wait for each purchase,
counted once even on a handover, plus six reads to verify a possible
one-cent underspend against the entire prefix. At the final pre-claim
check for each such purchase require room for the POST, one account and
order confirmation, six prefix reads and the final observation. A large
replacement may exceed the 512-call allowance. For example, 21 sales and
20 fractional purchases with supervised confirmation need 539 calls even
before the initial reads. Refuse that batch before submission. Additional
activity pages and delays may still exhaust the budget. On a restart, count
only work after the latest verified prefix of sales followed by purchases.
For a saved fractional funding decision use the same reconstructed order
sequence as reconciliation. Deferred buys have no request cost. Keep
the six final reads even when every proposed purchase was deferred.
Before that funding decision, reserve all proposed orders and the
separate buying-power checks.
Retain the full original plan for identity checks and reconciliation.
Reserve final observation even when all legs have receipts. Use at least the greater
of the pacing interval and elapsed time per request. This includes local
work and can conservatively refuse an opening after a slow replay. Reserve ten more
seconds for other work. Refuse a batch that already appears too large for
the remaining time or request allowance. This estimate cannot predict
later latency, partial fills, database work or pagination. Continue to
enforce the earlier local or broker deadline before each dispatch. If
the hard request limit is reached after a claim, preserve the unresolved
evidence. Never skip identity or account checks to fit the budget.

## Supervised handover

Use the same single-invocation budget, pacing and final permission
check for the first supervised account migration. A complete replacement
can involve twenty existing stocks, twenty new stocks and one Treasury
fund. Check the remaining time and request allowance before dispatch.
Do not nest budgets or share an allowance across sessions. Release the
budget even after a failure. After a definite broker acknowledgement,
allow the same bounded read-only confirmation as an automatic opening
within this single invocation. Check release before each lookup. Never
repeat a submission or poll after a missing acknowledgement, error or
expired window. An unresolved result at return still needs explicit
supervised recovery. Ordinary unguarded manual openings are unchanged.

For 41 acknowledgements confirmed at the first lookup, allow two extra
reads per order and one extra position check per sale. Include these
reads and four seconds per first wait in both automatic and handover
estimates. Reserve the same wait before a fractional purchase. Slower
confirmations may consume the remaining allowance. Never increase
the hard limit to finish a batch.
