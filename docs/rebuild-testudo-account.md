# Testudo PAPER account checks

Testudo keeps the simulated book separate from Alpaca. For the opening rehearsal,
the caller supplies an isolated PAPER journal, a read-only broker client, the
bound account and bill asset IDs, and the account inventory it proposes to use.
The caller holds the account lock throughout verification and use. Each check
returns a point-in-time observation. None writes to the journal, enables trading,
creates an approval or submits an order.

* First allocation requires a fresh journal, an empty account with positive
  cash equal to equity and prior equity, and no orders or current activity.
  The multiplier must be one. The after-close rehearsal can still illustrate
  a margin account, but that illustration cannot qualify the account.
* Continuation requires the latest verified Testudo approval. The caller pins
  the approval ID and the SHA-256 of the exact canonical proposal. The generic
  supervised opening journal supplies the receipt format. The proposal must
  identify its Testudo inputs and exposure. No other strategy can seed the
  account. Recheck receipts, dated activity, asset IDs, fractional purchase
  history, balances, last equity and buying power before using the observation.
  A gap requires an explicit recovery date matching that last opening. Check
  every intervening calendar day. Any unaccounted activity, unresolved outcome,
  disputed plan, partial opening or inconsistent history blocks continuation.
  A recovered inventory retains its recovery date and requires separate
  review before ordinary sizing can resume.
* Simulated dividends and unpaid claims never add to buying power. A posted
  dividend requires the existing reviewed opening cash links with a unique
  entitlement and activity ID. Reconcile gross USD and withholding to native
  activities and the exact change from verified cash. Prior payments cannot
  be claimed twice. Delayed fees use the existing separate fee proof.
* Before funding a mixed opening, verify exactly the sale receipts against
  positions, activity and posted cash. Stop if any purchase or funding
  record already exists. For a 7.5% rebalance the initial approval contains
  only sales. Its verified receipts support a separate funding rehearsal.
  A sale-only rebalance cannot seed the next opening because the corresponding
  purchases remain unverified. The journal still allows one approval per
  session. This change supplies no second approval or dispatch mechanism.
