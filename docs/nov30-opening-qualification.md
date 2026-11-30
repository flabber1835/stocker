# November 30 PAPER opening qualification

The retained exposure qualification recorded 33 twenty-stock scenarios. The 55% to 100%, 0% to 100%, and 0% to 55% transitions each ran in eleven venue conditions, including fractional, whole-share, mixed, partial, cancelled, resting, and restarted orders. Both protected Sentinel checks passed on November 29. The simulated venue converted each dollar purchase to shares at a fixed $100 and filled both portions at that price. Its recovery callback used the real reconciler with a fixture disposition. The separate native reconciliation suite exercised incremental fills and contradictory totals, largely against a ten-share quantity order. Neither fixture supplied the combination observed on November 30. [PR 649](https://github.com/flabber1835/stocker/pull/649)

The broker-response replay sends the captured order economics and trade amounts to the real parser with synthetic identities and session times. It starts with a nine-share partial observation, reconnects to PostgreSQL, and delivers the seven executions for the terminal dollar order. The order reported 27.751147267 shares with an average of 47.960539. Execution-level quantity times price totaled 1330.95999997998, and the seven posted debits totaled 1330.96. The test requires the PAPER recovery and cash gates to pass, one journal command, seven distinct fills and alerts, exact position and posted cash, and idempotent replay.

The negative control changes only the reported average to 47.960538. The first contradiction triggers another read. Replaying that observation at the same time still leaves the discrepancy unconfirmed. An independent later read that repeats the mismatch must raise a PAPER data-integrity refusal while preserving the two verified partial fills, their alerts, the exact terminal order and all seven source activities.

The 55%-to-zero full opening rehearsal also passes a multi-price execution through the production scheduler, worker replacement, recovery callback and settlement. The simulator reports the order average to six decimal places and retains exact activity prices independently. Select a fractional-size holding for which the broker's truncation differs from rounding. Require the original basket to finish before its cutoff with one order per intended trade, and reconcile the two execution prices against the terminal order in PostgreSQL.

The quantity-order regression matrix in `test_market_fill_rounding.py` covers
whole-share market buys and sells and fractional sales. Each starts with a
partial fill, then observes either a full fill or cancellation with a partially
filled remainder. The two prices produce a six-place truncated average that
nearest rounding would reject. Repeated recovery on new PostgreSQL connections
must preserve exact shares, execution principal, signed posted cash, terminal
state and one notification per execution. Sales begin with independently
reconciled purchase inventory. Changing the reported average beyond its valid
precision must preserve the previously verified partial command and fill rows.
The account-history reader has separate buy/sell checks for both truncation and
nearest rounding, contradictory averages and unchanged LIVE refusal. Scalar
boundary checks cover whole and fractional quantities at low and ordinary
Decimal precision. These are local provider fixtures, not native LIVE qualification.

The fifteenth required Alpaca contract covers the coherent and contradictory seven-execution replays. The complete Sentinel job executes both cases once. The Alpaca contract inventory and its protected merge verifier require both results in the collected suite and its execution evidence. The rolling shard retains the scheduler rehearsal in the same combined Sentinel test report.

The installation recovery rehearsal starts with the original fenced PAPER
account and the first two executions already durable. It checks that the
candidate records the five remaining executions using the existing order and
scoped read grant, retains the original execution keys and timestamps, and
reconciles the posted debit. A second recovery makes zero broker requests.
The older three-fill CRL rehearsal runs alongside this case.
