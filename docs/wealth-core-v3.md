# Wealth Core V3

Frozen offline profile `stocker.wealth-core-v3/1`. Changes to these economics
require a new version and a comparison against this one. V3 names the research
arm. It keeps the existing V5 selection rules. Sentinel only sets exposure.
No broker state enters this book. No output authorizes an order.

## Selection and sizing

Use permanent security and issuer identities, the certified split-adjusted,
dividend-unadjusted signals and the existing Median-5 ranking. Rank the top
10% by raw momentum (round up, minimum 25 where available) by durable score.
Reorder only the front three by median rank over up to five sessions. Require
nonnegative 21-session return. Exclude occupied or reserved securities and
issuers, terminal names and cooling securities. Keep the daily rank history
even when there is no vacancy.

* Use 20 slots. A fresh book needs at least 25 leaders and can choose up to
  20 names. After formation, choose at most one new name per close even after
  returning entirely to cash. Use the first available slot. Pending exits
  still occupy their slots.
* Require a valid current raw close and spendable cash exceeding 0.1% of
  total net asset value by more than $0.000000000001. A share can cost more
  than the available cash. Bind 5% of closing net asset value per admission.
* At the next opening, sell first, then buy in slot order. Charge 10 basis
  points per side. Round the smaller of intended dollars and remaining
  spendable cash down to cents. Divide by raw open times 1.001 and round
  down to nine share decimals. Debit actual all-in cost. Never borrow, round
  up or create a zero-share position. The cash threshold gates the decision,
  it does not reduce the opening budget.

## Ownership and settlement

Use reviewed terms on their effective session. Never infer a zero payout
from an incomplete record. Reject conflicting or unpriced economics. Keep
raw marks for valuation and a fixed forward split basis for signals.

* Apply splits to owned quantities before determining dividends. Entitlement
  precedes opening fills. Include the receivable in wealth once and settle it
  next session before fills, even after disposal.
* Supply a `TerminalNotice` when an admission veto is known before the open
  but the deal is not yet effective. It cancels the security's pending buy
  or preference and blocks reselection at this close without changing ranks.
  Supply it on every affected session until withdrawn or replaced by reviewed
  terms. Existing holdings still require valuation and follow ordinary exits.
  A notice never settles shares or cash. An effective event with unresolved
  economics must still block input preparation.
* A cash merger extinguishes the holding and its pending exit. Release the
  slot and start both cooldowns. Recognize the claim once in wealth. For
  **every** priced cash merger, restrict the proceeds through the recognition
  open. Default availability is that close, with first spending at the next
  open. A later modeled payment keeps the claim unavailable until its due
  close. These are research assumptions, not evidence of broker timing.
* For stock and mixed deals, use the [continuation basis](wealth-core-v1.md)
  with the delivered opening price, both signal scales and all consideration.
  Carry the slot, age, review and any exit. Aggregate before rounding,
  use reviewed cash in lieu for fractional residuals or explicit nearest
  whole, half-up terms when specified. With no cash distributed, translate
  entry and peak by the contractual exchange ratio and the two signal scales.
  Rounding changes delivered shares only. When cash leaves the position,
  including cash in lieu, use the value of the actual stock and cash package.
  Apply the revised conversions' cash
  restriction to their distributions. Only inherited stock deals with
  explicit historical opening credit terms may release cash at the open.
  Sell [spin-off children](multi-child-spinoffs.md)
  and adjust the parent reference once. A net opening price used as a
  residual proxy must be an explicit research input.

## One provisional choice

After formation, retain at most one identity after a confirmed **modeled**
miss, or when a known delayed deal credit alone prevents an otherwise
admissible purchase. Never retain an uncertain outcome, terminal cancellation
or ordinary lack of funds. No standing order or additional slot exists.

Recheck once at the first available decision close after a miss or at the
earliest pending deal credit. Require current leadership, freshness, identity,
price, vacancy, cooldown and funding checks. Recompute dollars. On failure
use normal selection and clear the preference. Earlier independent funds can
support a normal choice and clear it too. No periodic portfolio replacement.

## Holding and exits

Record signal opening price for entry. Start age zero and the peak at the
first owned close. Each subsequent session ages the holding once. Ratchet
the peak on priced closes. At or below 70% of peak, schedule a full exit.
This takes priority over the one review at age 119. Defer review without a
signal close. Exit on review only when strictly below entry **and** outside
the qualified leaders (absent or negative recent return). A pass is permanent.
Keep pending exits until resolved. On exit, block the slot and security at
ages 0 through 20, freeing them at 21. A ticker change never erases a block.

## Replay one session offline

From `rebuild/`, use the Python API with a saved prior close and the next
exchange session. Serialize the returned book to resume. With the same two
inputs the calculation is repeatable. Applying a completed session to its
own result or skipping a session raises an error.

```python
from stocker_batch.wealth_v3 import Book, Market, advance

day = advance(Book.model_validate_json(prior_json), Market.model_validate_json(market_json))
next_json = day.book.model_dump_json()
```

The caller supplies the complete certified cross-section keyed by permanent
ID, session-effective issuers known before fills, raw and signal opening
prices, owned signal closes and reviewed actions effective on that date.
Include held names even when unranked. Omitted owned signals block the
transition. Explicit null for an unpriced, unranked signal defers observation
while a raw valuation remains required. Identify untradeable openings
explicitly. A modeled missed purchase is a separate optional research fault.
The returned book carries ranks, the population and first-fill flags, pending
entries and exits, claims, cooldowns and any provisional selection. Each
session uses one leadership calculation for both reviews and new choices.

The caller owns source verification, superseded event dates and persistence.
The API has no market download, controller, order journal or dispatch path.

## Comparison boundary

The 13 December 2026 study inherited a formed whole-share book at the
31 July 2006 close. Its 5,031 subsequent sessions through 31 July 2026
are a comparison target. It did not test fresh fractional formation.
Compare choices, fills, claims, positions and wealth session by session.
Check clean V2/V3 agreement and separately test delayed payments and misses.
Keep the pilot off pending economic qualification and owner approval.

Private research evidence, SHA-256

| File | Digest |
| --- | --- |
| protocol.md | a434d6c50393056d5b555574a23e8b236db20d50ab6fa71a3c308ffcef416489 |
| timing.md | bbef1096b94a9c694521825bbafd94ad1fd3e3209044022d2a2bc1ae784e9b7d |
| cash-terms.csv | 111122a7802c3d1cf35103c544e34b93b40b57c073e3d36a841b85b48f203de4 |
| revised-dates.csv | 85a2c4b60a9eb902e1e5240b1c1389a01d9e26a0741cdeb209d6490d9f7638a6 |
| noncash-and-timing-sources.csv | ca763e18247ee1667bfe7c2be48a66e3734201b38c3730dbd34081160dfe6244 |
| data/V3.csv | 1996ad229c8a6c0f38f4ae3457f379fcbee82fe9920b63048db07dad0db764ff |
