# Stocker rebuild trading-day contract

This contract applies to the `rebuild` branch. The existing PAPER installation
on the Dell follows the [Sentinel deployment contract](sentinel-deployment.md).
The [legacy-paper-v1](https://github.com/flabber1835/stocker/tree/legacy-paper-v1)
tag records its baseline source and image. Rebuild broker tests use a dedicated
Alpaca PAPER account in Codex Cloud. Real-money operation requires separate
review and owner authorization.

## The two jobs

Use the exchange calendar to identify the closing session, the next trading
session and the permitted opening execution window, including holidays and
early closes. One worker owns a batch at a time, with a single execution
writer per account. Checkpoint progress in PostgreSQL and exit when the batch
completes or schedules bounded follow-up.

**After close**

1. Acquire the inputs for the completed session. Check coverage, instrument
   identity and applicable corporate actions before publishing the input
   snapshot atomically. Record its source and version. Reuse validation for the
   same immutable snapshot under the same rules. If inputs are late or
   incomplete, record the reason, retry within the allowed window and leave
   the next-session plan unavailable until a complete input set is admitted.
2. Advance Wealth Core from known strategy state. Sentinel determines exposure
   from the resulting shadow state. Broker positions, orders and fills belong
   to execution and reconciliation.
3. Persist the plan for the next trading session, bound to the input snapshot,
   strategy starting state and strategy/configuration version. Store the
   intended allocations or an explicit no-trade decision. Repeating the same
   inputs and state must return the same plan without a duplicate record.

**At the open**

1. Load the committed plan for the correct trading session. Check the account,
   environment, execution window, current orders and positions, and available
   funds. Record a skipped or blocked batch if a prerequisite fails. A late
   start outside the execution window can reconcile outstanding orders.
2. Execute through a shared paper/live order path with account-specific broker
   rules. The intended policy is dollar-denominated fractional market buys and
   share-denominated fractional sells, subject to broker support for the
   account and instrument. Use the exact reconciled share balance for a full
   exit. Enforce cash, long-only and unlevered limits.
3. Before sending an order, save its intent and stable client order ID. Use
   broker evidence to record acceptance, fills, partial fills, rejects and
   cancellations. If a response is ambiguous, keep the outcome UNKNOWN and
   reconcile by the original order ID. A recovery attempt must resolve that
   command before issuing another order for the same outstanding intent.
   Confirm a full exit only when the broker confirms a zero position.
4. Save the outcome for the dashboard and notifications. Keep unresolved
   commands durable and schedule follow-up when needed. The dashboard reads
   saved state through the same data source on phones and the TV.

## First implementation milestone

Take one frozen, versioned market-data snapshot and the required starting
strategy state through to one saved next-session plan in an offline test.

- Pin the canonical Wealth Core reference and compare its holdings and intended
  allocations, and Sentinel's target exposure, under the same inputs and
  starting state. Preserve existing historical fixtures. Record any approved
  economic change separately.
- Verify that rerunning this case returns the same plan without a second plan
  row. Verify that incomplete input produces a recorded failure and no
  executable plan.
- Keep the milestone offline. The next milestone can add the morning executor
  with a simulated broker, followed by a PAPER cycle that proves recovery after
  Alpaca accepts an order and the worker stops before recording the response.

Document exact open/close cutoffs, tolerances and follow-up deadlines with the
increment that needs them. Each increment adds regression tests alongside the
behavior it delivers.
