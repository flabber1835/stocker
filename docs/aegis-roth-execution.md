# Held Roth execution, Releases 5.12 and 5.15

This release tests the order and recovery contract. It has **no LIVE
transport**. The only wire fixture takes a function and a synthetic account
UUID, without an address, key or network library. The live entry point
always refuses. Installing, initializing, restoring or rebooting conveys no
authority. Even fixture writes require a disposable test database. Activation
needs a separate owner decision and implementation review, including an
authorized transport, independent current account, settlement and fee evidence,
per-order clock and market rechecks, and incident release procedures.

## Authority and sequencing

Use a new PostgreSQL database dedicated to one binding. Never adopt an
existing database, PAPER order, or partially initialized journal. The durable
schema is roth_execution. It can be provisioned on aegis_roth_<account hex>
or qualified in the existing isolated disposable database fixture. Its single
immutable binding pins the account UUID, mandate digest, initial opening,
capital ceiling, and whether reuse of posted proceeds is approved. Every
transaction checks the binding under an account lock, uses synchronous commit
and UTC, and refuses an armed gate. Hold is persistent and has no reset.
Keep model computation and execution evidence separate.

Reuse the [held opening policy](aegis-roth-safeguards.md) including its
immutable plan, evidence and stage checks, exact posted sale and fee proof,
separate recovery evidence for intervening activities, and once-only activity
identities. All stage intents commit together as UNKNOWN. One durable client
identity per account, session, asset and side survives changing market
inputs. The full internal request digest still pins the exact guarded plan.
After a stage, reconcile the terminal broker inventory including available
cash and the exact asset UUID, ticker and decimal quantity set, with no open
orders, before a later opening. Same-day purchases after sales require the
guard's independent fresh posted inventory. An unexplained inventory mismatch
holds the binding. Pending orders cannot count as a matched inventory.
A canceled or rejected group still needs a reviewed next-opening recovery.
Never replace rejected orders or liquidate through another path.

## Wire and failure rules

A fixture must supply actual order-shaped JSON over the Alpaca
[client ID lookup](https://docs.alpaca.markets/us/reference/getorderbyclientorderid)
and [submission](https://docs.alpaca.markets/us/reference/postorder) routes.
Use only simple regular-session DAY market orders with one size, decimal
purchase principal or fractional sale quantity. Validate the echoed client,
order and asset identities, terms, status and cumulative fill. Require
independent sale fees and the actual last-fill timestamp. Missing facts keep
the receipt unresolved. A partial or canceled fill can use a separately
verified fill timestamp when the order omits it. Preserve cumulative facts
and stop on regressions. No new order follows a partial or an unresolved
result. A [cancel request](https://github.com/alpacahq/alpaca-py/blob/master/alpaca/trading/client.py#L203-L216)
targets only a previously observed open UUID,
once. Even an accepted cancellation needs a subsequent order lookup under
the [order lifecycle](https://docs.alpaca.markets/us/docs/orders-at-alpaca).

Recheck the policy using fixture time before each send. The fixture clock
is fixed unless the caller supplies a clock. [Release 5.15](aegis-roth-paper-pricing.md)
pins prior raw closes in the plan for allocation. Actual fills determine
the shares bought and net dollars sold. An overnight move alone has no
effect on delivery status. Continue to reject changed order terms and
incomplete postings. A shortfall after sales keeps the purchase group held.

On conflicting evidence commit the incident and stop together. Keep the
existing accepted economics and record the prior observation plus the
contradictory normalized observation separately. Never archive arbitrary
provider bytes. When malformed order JSON cannot be normalized, retain a
digest of the exact response and its command identity. The archive includes
this append-only trail, even when an earlier manual stop takes precedence.
Snapshots can be compared with the independently retained source by digest.

1. A committed ready row proves no delivery attempt. Require a clean lookup
   before delivery. An unexpected existing order blocks the entire binding.
2. Commit possible delivery before submission. Recheck the gate and retain
   its lock through the individual simulated call and receipt commit. A halt
   can block subsequent calls. It cannot retract one already in flight.
3. A crash before the delivery marker leaves the row ready. A crash after
   that marker, including before the call, leaves potential exposure. On
   restart look up by the original client identity only. Never resubmit on
   timeout, malformed response, missing order, restart, or ambiguous result.
   The same rule applies to cancel attempts. Untouched siblings stay ready
   for review. There is no automatic retry or false terminal receipt.
4. Recover a bounded canonical image against an independently kept SHA-256
   in a fresh initialized database. Replay the opening and result history,
   verify the derived ledger, delivery identities, broker observations and
   matching inventory proofs, and fence the recovery permanently. A stale
   backup cannot establish absence of later orders. Independent comparison
   with the broker and latest archive remains mandatory before any future
   change of authority.

## Interrupted simulation

Only a stopped disposable fixture may retire the entire untouched suffix of
the latest opening. Require the original plan and an explicit empty open-order
set. Serialize retirement against outstanding preflight lookups. Reject any
possible submission without a complete terminal receipt, conflicting evidence,
or a partially executed cancellation. An attempted prefix must follow the
original send sequence. A missing lookup never clears a delivery marker.

In one locked transaction, compare actual cash and positions against the
terminal prefix and persist the exact retired request IDs with the inventory
proof. Delivery reports these rows as retired. Their original journal outcome
remains UNKNOWN without a synthetic broker receipt. There is no next opening,
resumption, or release. The held-roth-execution/2 image and AEGIS-ROTH/2
envelope verify the suffix and proof again on restore. Keep older synthetic
images with their original recovery software. Never import them as version 2.

Exercise the adapter and journal using only synthetic fixtures, including
loss before and after submission, malformed and duplicate observations,
partial cancellation, missing fees, reboots, an intervening halt, wrong
bindings, changed history and fresh-database replay. No qualification reads
or writes a broker account.
