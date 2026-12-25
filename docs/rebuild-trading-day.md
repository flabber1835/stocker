# Stocker rebuild trading-day contract

This contract applies to the `rebuild` branch. The existing PAPER installation
on the Dell follows the [Sentinel deployment contract](sentinel-deployment.md).
The [legacy-paper-v1](https://github.com/flabber1835/stocker/tree/legacy-paper-v1)
tag records its baseline source and image. Rebuild broker tests use a dedicated
Alpaca PAPER account in Codex Cloud. Real-money operation requires separate
review and owner authorization.

The [Wealth Core V3 contract](wealth-core-v3.md) freezes the next offline
research profile. Existing plans, receipts and PAPER commands keep their
original strategy versions.

## Read-only Alpaca PAPER observation

From `rebuild/`, run `python -B -m stocker_batch observe-paper` with the
dedicated Codex Cloud bindings `STOCKER_ALPACA_PAPER_KEY_ID`,
`STOCKER_ALPACA_PAPER_SECRET_KEY`, and `STOCKER_ALPACA_PAPER_ACCOUNT_ID`.
The account ID is the native Alpaca account UUID. Configure the expected ID
independently of the response being checked.

Use HTTPS GET requests to `paper-api.alpaca.markets` without redirects. Read
the account once and match its ID before reading positions and open orders.
Read each collection once with a request timeout and leave any credentials or
raw account responses out of the command output. The single open-order request
allows up to 500 results. Treat a full page as incomplete and block rather
than report it as a complete list.

The command prints cash in USD, position quantities, and open-order identities
on success. Configuration, identity, transport, and response failures print a
blocked outcome. This observation exits after one pass and requires no trading
journal connection. CI uses synthetic HTTP responses and does not require
Alpaca credentials.

## First Alpaca PAPER buy

Run `paper-buy YYYY-MM-DD SYMBOL` as an explicit, one-time integration test.
It creates a single manual $100 buy plan for an active, fractionable US equity
and submits a DAY market order with dollar notional. It uses the same dedicated
PAPER account bindings as `observe-paper`. Set `STOCKER_PAPER_DSN` to a separate
PostgreSQL database initialized with `init-paper-db`. The existing opening
journal is bound to the verified PAPER account on the first order intent. A
simulator journal cannot be adopted for this test, and the simulator refuses a
journal already bound to PAPER.

Use one stable client order ID per PAPER account for this one-time buy. The
session, symbol and journal do not affect that ID. An empty journal looks up
the ID at Alpaca after verifying the account. An existing order blocks a new
submission, and only an HTTP 404 from the order lookup permits first-use checks
to continue. Competing journals send the same ID, which Alpaca requires to be
unique. The local plan request ID still binds the selected session and symbol.

For a new order, check trading status, at least $100 in cash, no short positions
and no open orders. Use Alpaca's market clock to require the selected New York
date and a regular open market. Reserve the last 60 seconds before the broker's
reported close as a submission buffer. Use elapsed monotonic time to enforce
the resulting deadline before journaling and again just before dispatch. Commit
the manual plan and client order ID in the same database transaction before
submission. An account lock spans this transaction and the broker request. If
the deadline passes after the commit, record that the order was blocked before
submission.

Reruns of a pending intent verify the account and look up that ID once, even
after market close. A missing or inconclusive lookup leaves the intent UNKNOWN
and never authorizes another submission. Match broker ID evidence against the
client order ID, symbol, side, size and order type. Multiply shares by average
price and round the gross fill value to USD cents using half-even rounding.
Permit a one-cent difference for a full fill, and keep UNKNOWN if any rounded
fill value exceeds the requested dollars by more than one cent. Keep valid
partial and pending fill evidence in the journal, and reuse terminal results
without broker requests. CI exercises the command with a disposable PostgreSQL
database and synthetic HTTP responses, including a crash after Alpaca accepts
the order and a replacement journal.

## First Alpaca PAPER full exit

Run `init-paper-db` once to upgrade the existing PAPER journal. Then use
`paper-sell YYYY-MM-DD SYMBOL` for the reconciled one-time buy. The sell uses a
separate intent linked to the original buy plan, including when both orders
are placed in the same session. The journal keeps each order and outcome.

Use a stable sell client order ID derived from the original buy ID. On the
first attempt, verify the bound account and look up the sell ID before
submission. Proceed on HTTP 404 only. Require the same market window and
fractionable asset checks as the buy, no open orders, and exactly the long
position established by the buy. Submit a DAY market sell with the broker's
exact share quantity. Persist the sell intent before the request. Hold the
same account lock across both operations.

A sell of uncertain submission status only looks up its original client order
ID. If the submission window expired after journaling and before the HTTP
request, the journal records that the order was unsent. A later invocation can
retry it under the same ID after fresh preflight, including the broker lookup.

Match the requested share count and all order identity fields. Once a broker
order reaches a terminal state, check that its fill and the current position
account for all requested shares. Preserve partial fills and the verified
remaining share count. Record a full reconciliation after a fill for the
entire requested share count and a broker observation of zero shares.

To trade a verified remainder, explicitly run
`paper-sell YYYY-MM-DD SYMBOL --resume-after CLIENT_ORDER_ID` with the terminal
sell's client order ID. The previous sell must have a terminal broker outcome
and positive remaining shares. Recheck the position before submission.
Derive the successor ID from the previous sell ID and keep both orders in the
journal. Repeating the same continuation recovers or returns that successor.
An ordinary rerun returns a saved terminal result without a broker request.

## First saved-plan PAPER batch

Use the existing `plan-close SNAPSHOT` command to save the qualification plan.
For this test, run it with `STOCKER_PLANNING_DSN` set to the initialized
`STOCKER_PAPER_DSN`. Set `STOCKER_PAPER_COORDINATOR_DSN` to one shared PostgreSQL
database for all planned execution on the account. Initialize it with
`init-paper-db`. A single database may serve as both the coordinator and the
journal. Keep one writable coordinator during recovery and restore its
approval and submission records before resuming execution.

Run `paper-approve YYYY-MM-DD PLAN_REQUEST_ID` to create the approval for the
configured PAPER account and target session. This records the identity of the
exact saved result in the coordinator and prints an approval ID. Approval
uses canonical JSON, the account and session, and a coordinator-generated
nonce. Repeating approval for the same saved result returns its existing ID.
Run `paper-open YYYY-MM-DD PLAN_APPROVAL_ID` by hand with that ID. The command
checks the approval against the saved result before contacting Alpaca. The
first slice accepts a no-trade plan or one full exit from the held-position
planner. The exit key must be a literal Alpaca equity symbol.

Reuse the same account lock, order journal, deadline, sell and reconciliation
path as the one-time exit. Keep the account binding and first pending intent in
one transaction. Use one stable broker client order ID for the account and
planned session, including when a replacement database contains a conflicting
plan for that session. Record the plan and approval IDs in the journal. Before
each POST, commit a unique claim on the broker order ID in the shared
coordinator. A competing journal may only look up that order. Keep an acquired
claim after a broker request or any uncertain outcome. Release it only when
the worker proves the submission window elapsed before the network request.
Block new sells while another order in the journal has uncertain broker
evidence. The manual command also accepts the same explicit
`--resume-after CLIENT_ORDER_ID` for a terminal sell with a verified remainder,
during the original plan's session. Other days may reconcile that plan using
its original session and approval ID.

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

## Recovery after a correction or missed execution

**Design for the rebuild.** Keep Wealth Core selection, holding and exit
rules, Sentinel's recovery checks and the Owned55 ceiling unchanged. A time
limit on waiting for data or an order is never a signal to restore exposure.
Never reset the portfolio to force agreement. The current PAPER commands
still enforce the receipt, conflict and handoff rules below. This design
does not enable automatic plan replacement, trading or the pilot.

### Three records with separate owners

| Owner | Durable record | What it determines |
| --- | --- | --- |
| Market data | Accepted session inputs, source, publication time, version and any correction to a prior version | Which information was available at each decision |
| Wealth Core and Sentinel | Modeled holdings, cash, claims, pending decisions and controller state, linked to the predecessor, inputs and rule versions | What the strategy intends to own and how much to expose |
| Execution | Account targets, approved plans, claims, broker orders, fills, positions, cash and receipts | What the account actually owns and what remains outstanding |

Keep the inputs needed to reproduce a decision, including the dated
universe and security identities, raw and signal prices, volumes, benchmarks
and corporate actions. A fingerprint alone cannot reconstruct them. Retain
the counts behind breadth, leadership readings and the reasons for exposure
changes. Store each accepted version once and reference it from checkpoints
and plans. Preserve the original history when a correction arrives.

Only execution talks to the broker. Opening evidence gates the funded
handoff. It cannot change the modeled fill price or quantity, ranking,
cooldown, or controller inputs. A missed broker purchase cannot free a
shadow slot for a different stock.

### Replay a verified correction

1. Distinguish a retry from a revision. Reuse a completed result for the
   same inputs, predecessor and rules without refetching or recomputing it.
   A conflicting snapshot alone cannot authorize a repair. Record the
   discrepancy and block new dispatch on affected plans pending resolution.
   Continue reconciling existing orders. Resume the original history only
   if the discrepancy is resolved in its favor.
2. Once source evidence verifies a correction, record which version it
   replaces and why. Identify the earliest affected session, including
   effects on price basis, eligibility, lookbacks and entitlements. Start
   from the last trusted checkpoint **before** that session. Restore its
   feature history, rank history, formation and first-fill flags, positions,
   ages, peaks, cooldowns, claims and pending intents, plus Sentinel's
   streaks, latches and rearming state. If no compatible checkpoint exists,
   replay from a verified origin or stay blocked.
3. Advance only the affected history through the latest completed session
   in exchange order. Apply modeled openings and actions exactly once,
   then run Wealth Core and Sentinel using the pinned rules. Reuse unaffected
   inputs. Historical replay has no broker access and creates no executable
   orders, approvals or receipts. Never rewrite actual trades or cash flows.
4. Stage the result separately. Under the same writer coordination used for
   approval and dispatch, verify the predecessor and input versions are
   still current. Atomically publish one corrected strategy history and
   prevent dispatch from superseded plans. A crash or competing repair
   must leave one authoritative history. A rerun resumes or returns that
   repair without repeating completed work. Preserve all original order
   identities and outstanding claims, including any submission in flight.

### Disputed plans

A second validated close request with a different fingerprint for a published
session records `SESSION_ALREADY_PLANNED`. Preserve the first publication,
approval and execution history. Keep the conflicting input or selection with
the original and conflicting request IDs. An exact retry preserves the
earlier result and cannot reopen a reviewed conflict or clear a hold.
If a second journal presents a different published plan for the same
account and session at PAPER approval, hold the already approved plan
in the shared coordinator. Keep the existing approval available for
reconciliation. Never approve the competing plan as a side effect.

Use the simulator database for offline holds and the existing shared PAPER
coordinator for all journals of the dedicated PAPER account. Initialize the
journal and coordinator with `init-paper-db` before upgrading, or use
`init-db` for the simulator. Configure `STOCKER_PAPER_COORDINATOR_DSN` also
when using synthetic `plan-close` on a PAPER journal. Commit the shared hold
before acknowledging a PAPER conflict locally. A crash in between can leave
a safe hold. Retrying completes the local record. If the coordinator cannot
be reached, keep the discrepancy pending locally and repeat that close
against the restored coordinator before using another copy of the journal.
An isolated journal cannot warn other machines during a network partition.
Retain the discrepancy in the reporting journal as well as in the shared
coordinator. Only the shared review authorizes PAPER dispatch. A missing
coordinator record after restore blocks new work even if the approval
survived. Run `init-paper-db` with the restored coordinator configured to
forward missing evidence. This never transfers a clearance. A confirmation
applies only to the original plan ID in that session. A journal with a
different or missing plan for a reviewed date cannot use it to resume.

Initialize the coordinator first. During upgrade, import old session conflicts
from the saved refusal and its original plan. The incoming payload was never
stored for those rows. Check the source separately. Repeating `init-paper-db`
also forwards any outstanding local disputes to the configured coordinator.

One database serves one account history. Until review, block new approvals,
orders, remainder attempts, no-trade receipts and funded continuation for
the disputed session and later sessions. Serialize the final check against
new disputes for each dispatch, including each leg of a batch. A PAPER
revision against an immutable published session can register during broker
preflight without waiting for the whole batch. New publication still
requires account ownership. Protect the final check and submission against
both shared holds and local reports during an outage. A request already
in flight can complete. Keep recovering attempted orders by their
original IDs, preserve claims and return completed results without a new
broker request. A dispute cannot turn an uncertain attempt into a failure.

After verifying the source evidence, review the pending records in
`stocker_rebuild.plan_disputes` on the simulator or shared coordinator.
Run the following against the simulator
or include `--paper` to use the shared coordinator. Reject a review when its
mode differs from the database, even when both settings name one database.
Only a PAPER database may receive a shared hold.

```sh
python -m stocker_batch review-plan PLAN_REQUEST_ID CONFLICT_REQUEST_ID confirm-original --evidence REFERENCE
```

The review names the most recent unresolved conflict for that exact plan.
Review each outstanding conflict separately, newest first. A newer conflict
invalidates an older clearance until the newer one is reviewed. Confirming
all discrepancies in favor of the original permits ordinary execution
checks to resume. Use `retire` when evidence rules out the original. Retirement
keeps execution blocked pending a separately verified correction. No review
creates a replacement plan, an approval, an order or a receipt. Keep the
pilot disabled. This increment does not implement history replacement.

### Reconcile the remaining difference

Resolve earlier commands by original client order ID. A missing or mismatched
receipt, UNKNOWN outcome, working order or unresolved partial fill blocks
dependent orders and the funded close. A repair cannot release a submission
claim or turn a missing receipt into a no-trade result.
A terminal partial sell still follows the explicit remainder procedure.
Neither a timeout nor a new data version establishes that an order failed.

At the next permitted opening, use only a plan approved for that session,
account and exact current result. Changed inputs or targets invalidate the
old approval for new dispatch. Recheck that the approved version is still
current under the account lock before each new submission.

Keep [persistent account targets](persistent-account-share-targets.md) for
continuing positions at unchanged exposure, including the defensive sleeve.
Price drift alone creates no trade. Project entries, exits, exposure changes
and verified share-unit changes onto the account. Compare the latest valid
target with confirmed positions, cash and commitments. Net by security.
Do not repeat yesterday's order. If a known missed buy is no longer wanted,
there is nothing to buy. A no-trade opening still needs its own receipt.

Use the existing journal, coordinator and submission limits. Sell before
buying, use the confirmed fractional balance for a full exit and cap dollar
buys by available funds after reservations. Record any residual and its
reason. Never borrow or sell an unrelated winner to force convergence.

### Offline Sentinel replay after a breadth correction

The first exposure regression uses the compact champion with Owned55 from
the [formed study](https://github.com/flabber1835/stocker/tree/769230484355b7a8b8c77c748956b6cbd930ee41/research/formed_20y).
Replay one XNYS close at a time from a fresh research origin or its preceding
in-memory checkpoint. Accept the measured stock and leadership observations.
Compute the five-session change in damaged holdings from the last five
fractions in the checkpoint. Preserve historical floating-point comparisons
for this reproduction, including the below-threshold float difference from
13/20 to 19/20. Require every available close of the five-session history
on restart. Never accept a saved change, trigger or target as input.
An explicit missing trailing return can supply no positive evidence during
warmup. Require each shadow return after its full lookback and leadership
returns from the 20th and 40th observations in the retained profiles.
Keep the native stress state, leadership recovery and independent Owned55
ceiling separate. A zero target takes precedence over both 55% ceilings.
The result applies at the following open. This offline calculation produces
no plan and changes no PAPER command.

Use synthetic observations in CI. On 15 January 2008 substitute 9 damaged
holdings out of 13 for 10 out of 13. At 100% damage on 23 January the rise
crosses 30 percentage points only on the altered path. Check the 78 divergent
close targets through 13 May, agreement on 14 May for the 15 May open, and
replay of the corrected observations from the 14 January checkpoint. Retain
the original path. Agreement of targets cannot restore a past wealth gap.
Keep private research inputs out of CI. The fixture qualifies this controller
case only, leaving stock selection and account execution to separate tests.

### Offline Sentinel checkpoints

Use one history per offline PostgreSQL database. Run `init-db` and then
`replay-sentinel OBSERVATION.json --origin` for the first measured close.
For each following close use `--after CHECKPOINT_ID` with the ID returned
for the preceding close. Require the next XNYS session. Never infer a new
origin from a missing checkpoint. A fresh origin has no prior history and
cannot stand in for an already formed strategy.

Serialize writers and commit the observation, predecessor, controller and
format version, complete checkpoint and next-open decision together. Pin
these bytes with SHA-256. Preserve the five damage fractions, stress episodes,
anchor, rearming flags, leadership and recovery counters, divergence latch
and Owned55 state even when another rule masks their effect on the target.
Read only the requested record or the latest predecessor on continuation.
An identical retry returns the original decision without advancing Sentinel.
After acquiring the writer lock, read the current journal mode and the
winning worker's commit. Top-level replay uses PostgreSQL READ COMMITTED.
If an enclosing transaction has a fixed snapshot, refuse before computing
the close. Retry in a fresh transaction so the lock holder sees new commits.
Refuse a conflicting observation, wrong predecessor, incomplete or damaged
record or incompatible version. Preserve the accepted history for later
comparison. This step does not publish corrections, update the evening
planner, use a PAPER journal or create orders.

### Offline evening plan with Sentinel

Use `plan-close SNAPSHOT` with schema `stocker.sentinel-close/1` in an
offline journal. This is a single-close comparison from a prepared shadow
book. Keep the synthetic snapshot, optional admission and prior book fields
from the held-position replay. Set `prior.controller_mode` to `sentinel`
and require `prior.checkpoint_id` to name the preceding Sentinel close.
Only the literal `origin` starts a new research history. The original
`stocker.offline-close/1` fixture retains its full-risk restriction.

Supply `signals` for the same session with the measured shadow returns,
damaged and green breadth, stop count, SPY and recent leadership readings
from offline replay. Derive shadow NAV and drawdown from the newly marked
book and its running peak using the historical float comparison. When
continuing from the preceding checkpoint, its NAV and the starting peak
must reproduce the saved drawdown to within 1e-15 in absolute terms.
This allowance covers binary float rounding in the consistency check only.
Both values must give the same result at every drawdown threshold. Formation
handover has all the original marks and requires exact agreement. See
[drawdown parity](rebuild-drawdown-parity.md).
Refuse missing or conflicting evidence. A caller cannot supply the exposure.
This step uses prepared returns and breadth. It does not independently
reconstruct those measurements or qualify multi-session book formation.

Advance Sentinel once or reuse an identical checkpoint. Commit the next
open's projection and its checkpoint together. Bind the request to the
input, predecessor, planner and controller versions. A retry must reuse
the completed projection after checking its frozen input, dates, plan
digest and checkpoint link. A missing predecessor must remain retryable.
Keep the shadow holdings, cash, peaks, ages and pending operations independent
of the controller. Record the shadow buys and exits separately from account
weights. Multiply continuing marked notionals and pending entry dollars by
the 0%, 55% or 100% Core fraction before dividing by shadow NAV and flooring
each weight to 12 places. Exclude pending exits. The BIL weight equals one
minus the Core fraction. Unallocated Core cash and rounding residue remain
cash. These are nominal weights for comparison only. Price drift alone
does not authorize rebalancing.

Store the result as `projected` in the close journal. The simulator and
PAPER executor cannot dispatch it. No change to the scheduled jobs,
account share targets, order sizing or pilot authorization follows.

### Recovery qualification

Add small deterministic fixtures to required `offline-planning` CI alongside
each implementation increment. Run a clean path and a perturbed path with
the same subsequent inputs. Check the following separately.

- **Strategy state.** After a verified correction and replay, require the
  clean holdings, quantities, shadow cash, claims, pending decisions,
  exposure and decision-relevant state under identical inputs. Compare
  every replayed session and the next decision after restart. Include a one-day
  breadth error with a five-session echo, delayed re-entry, a missing ranked
  security, a revised split and a corrected dividend.
- **Execution.** Inject a known missed buy or exit, a partial fill, a late
  or duplicate receipt and a crash after submission. Verify the original
  order is recovered, stale approval cannot dispatch, and no shares, cash
  or dividends are posted twice. Test an unaffordable remainder.
- **Convergence and work.** Interrupt publication and retry the repair.
  Require one published result. On an unchanged close rerun, assert zero
  extra data fetches, strategy transitions, orders and cash credits. Measure
  sessions to matching targets and state, account weight differences and
  the remaining wealth gap. Report any gap still open at the end of the
  test. Restoring the intended exposure cannot undo an earlier loss.

Keep the unattended PAPER pilot off until session-by-session economic
equivalence is demonstrated, including independent formation. Preserve
historical references and explain differences against the intended rules.
Passing recovery fixtures alone cannot qualify the strategy or authorize LIVE.

### October 16 controller comparison

The October 16, 2026 decision is resolved. With the recorded October 15
state, both the original system and the rebuild selected 55% for the
October 19 opening. Clearing one existing protective limit in the comparison
reproduced 100% with the other inputs unchanged. The check on `387382d12`
was repeated on `0fc10ff34`, where all 11 controller fields matched.
No controller change was needed. This comparison starts with recorded state.
The separate formation check must establish how that state was reached.

The private qualification report `Stocker-qualification-0fc10ff34.md` records
the archived evidence check. Its SHA-256 is
`6f06a1f738e5641c2c4df91fa52a3f2095c393a92862e888e6e4a3ff00bed396`.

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
  with a simulated broker, then prove recovery when a simulated fill was
  committed before the executor recorded the response.

Document exact open/close cutoffs, tolerances and follow-up deadlines with the
increment that needs them. Each increment adds regression tests alongside the
behavior it delivers.

## Simulated morning orders

The first morning job reads one committed single-exit plan for an explicitly
selected session. One disposable PostgreSQL database represents one simulated
account. The broker fixture seeds its own share balances independently of the
plan. Use the recorded plan's 4.5-share exit and retain the other holding.

A missing plan records a blocked outcome for the requested session. An
unsupported or malformed plan records its blocked outcome against that plan's
identity. At the opening boundary, require a published plan with a valid
session, order maps and positive decimal sizes. Verify that its target session
matches the journal session before recording an order intent.
Keep these outcomes and successful no-trade outcomes in the opening journal
even when no intent exists.
Retries return the saved outcome for the same session and plan identity.
A plan that arrives after a missing-plan outcome gets its own execution claim.

Each simulator database represents one account. Hold its PostgreSQL session
lock across the opening job, including the separate intent and simulator
transactions. On a new or quiet session, including one with no plan or no
orders, make one pass over UNKNOWN intents by original client order ID. If an
intent from an earlier replay session has no receipt, the simulator may close
it as expired only by reserving its ID and saving a rejection atomically. This
prevents a late delivery from executing that ID. A competing reservation or
inconsistent evidence leaves the outcome UNKNOWN. A same-session rerun keeps
an unresolved intent for later reconciliation. A new order with another
UNKNOWN intent records a retryable block against that ID and reuses an identical
block on rerun. This expiry rule relies on the simulator's database ownership
and requires separate broker evidence before use with Alpaca.

Persist the order intent, exact share quantity and stable client order ID
before submitting a sell. The intent remains unique per plan and client order ID.
The simulator commits the full fill, position update and cash credit together
in a separate transaction. It uses the stored quote and exact share quantity
to calculate proceeds. A missing quote or position mismatch commits rejection
evidence under the original order ID and leaves the balances intact. Complete
the intent after reading the matching rejection or verifying the matching fill
and a zero position. Previously saved share-only sell receipts remain readable.

Reruns of a settled intent return its saved result. For an UNKNOWN intent,
look up the simulator outcome and any remaining position together by the
original client order ID. Record reconciliation only when the fill matches the
intent's security and full quantity and the simulator reports a zero
position. Missing or inconsistent evidence leaves the intent UNKNOWN. This
recovery path never submits an order. New submissions use the same evidence
check after the simulator commits, and a concurrent recovery returns the
result recorded by the first worker to settle the intent.

The simulator reserves the client order ID in the same transaction that writes
its fill or rejection. A repeated buy or sell delivery keeps the first committed
outcome and leaves cash and positions untouched, even if the quote or available
cash has changed. On initialization, existing receipts reserve their IDs too.

Run `python -B -m stocker_batch init-db` to add the journal and simulator
tables to the planning database, including when upgrading an existing simulator
database. The test runs
`python -B -m stocker_batch simulate-open 2026-11-27` against the
seeded test database after planning. Verify that the simulator can see the
committed intent before accepting the sell, that the other holding is still
present and that a second invocation makes no writes. Also stop the worker
after the fill commits and before the outcome is saved. Verify that recovery
looks up the original ID once and makes zero submission calls.

### Dollar-denominated buy fixture

The simulator also accepts one saved purchase for the selected session. The
fixture's `buys` map binds a security ID to a positive dollar amount written as
a decimal string. Existing exit-only plans may omit `buys`. Each plan in this
slice contains at most one order. The fixture supplies a $100 buy independently
of portfolio sizing and seeds the simulator's cash and $80 quote independently
of the plan.

Journal the buy's notional and original client order ID before submission. The
simulator checks available cash where it debits the account. It commits the
debit, 1.25-share credit and fill evidence together at the fixture price. A
missing quote, insufficient cash or a quotient that cannot be represented
exactly to nine share decimal places records a rejection without moving cash or
shares. The simulated account cannot borrow cash. A buy, full sell and later
buy can share the account's proceeds across replay sessions.

Use the same account lock, journal and outcome lookup for buys and sells. A buy
recovery checks the original ID, security, requested dollars and fill evidence
before recording the outcome. A same-session rerun after a crash before
evidence exists leaves the intent UNKNOWN. A rerun after the broker commits the
fill reconciles without submitting an order. `init-db` also upgrades existing
simulator databases to store the proceeds from newly executed sells.

## Offline held-position replay

The initial replay uses a synthetic close and a prepared settled shadow state.
The entire miniature universe consists of the existing holdings and falls
below the canonical minimum population for admissions. The snapshot supplies
an unadjusted mark and a split-adjusted signal close for each holding.
Corporate actions, pending intents, receivables, rank reviews and active
exposure or recovery regimes need their own cases. A stop takes priority over
the rank review when both come due. A valid stop schedules an exit for the
next session and leaves the shares in the marked shadow book at this close.

Use the pinned XNYS exchange calendar to verify the prior session and derive
the next session offline. The selected case starts in full exposure without
active stress, recovery or impairment and stays above the thresholds for
entering those regimes. Compare the session, shadow cash, net asset value,
share counts, updated peaks and ages, pending exits, intended weights and
Sentinel exposure to the separate legacy run. Round target weights down to
12 decimal places and leave the residual in cash. Apply the same rounding to
the legacy witness for comparison. Compare legacy numeric values, including
weights and cash weight, with absolute tolerance of 0.000000001 or relative
tolerance of 0.000000000000001, whichever is larger. Check flooring and cash
conservation separately on the rebuild output. Compare holding and weight
membership, exit membership, sessions, and holding ages exactly. Extend the
reference history to cover the age of the oldest holding.

For the offline compatibility slice, project the peak and current signal
price to the pinned legacy float representation for the inclusive stop
comparison. Keep the original decimal prices for stored peaks and marks, and
keep the exact share quantities. Version this decision rule as `held-close-v2`.
Previously published plans keep their version and remain immutable. This plan
is offline evidence.

Store the frozen input and plan together in one PostgreSQL transaction.
A fingerprint binds the input and starting state to the planner version.
Identical requests reuse the stored result. For a new fingerprint, use a
transaction lock and recheck the result after acquiring it. Closing commands
use Read Committed for their own transaction so the recheck sees the winner's
committed result, including when the database defaults to a stronger isolation
level. This setting applies only to the closing transaction. Once the input
schema and adjacent exchange sessions validate, lock the target session and
check for a published plan before running the strategy. A different request
for a published session records a [dispatch hold](#disputed-plans). Record invalid inputs with the fingerprint and a
reason. They publish no plan.

A missing or unreadable snapshot file also records a blocked result. Identical
retries reuse the existing outcome for the path and failure reason. A readable
file uses its content identity and can publish a plan. Reject out-of-range
closing sessions before calling the exchange calendar.

Reproduce the reference using the separate checkout pinned by
`legacy-paper-v1`. The capture script exercises the canonical production
session kernel and its legacy target projection against the same frozen input.
New runtime and CI imports are confined to the rebuild package and ordinary
dependencies.

Require the GitHub Actions `offline-planning` status check for pull requests
into `rebuild` through a repository ruleset. Use the pinned Python patch and
dependency versions in the rebuild workflow. Allow up to 35 minutes for
setup and the full offline suite, including disposable database and restore
tests. A timeout leaves the required check incomplete and blocks merging.


To run the first checks, install `rebuild/requirements.txt` in a Python 3.12
environment and set `STOCKER_TEST_DATABASE_URL` to a disposable PostgreSQL
server. The test role creates an isolated database for each test. From
`rebuild/`, run `python -B -m pytest -q -p no:cacheprovider`.

To regenerate the committed reference fixture, run the following from
`rebuild/` with the test dependencies and the pinned legacy cryptography and
HTTPX dependencies installed. Set `LEGACY_CHECKOUT` to a separate checkout of
`legacy-paper-v1`. Review the captured output against the committed fixture
before updating any expected values.

For the additional witnesses in `legacy-held-variants.expected.json`, apply
each case's dotted-path overrides to `tests/fixtures/held-session.json` and
serialize the resulting input with `json.dumps(payload, sort_keys=True)`
before running the same capture command on that input.

```sh
python -B tools/capture_legacy_held_session.py "$LEGACY_CHECKOUT" \
  tests/fixtures/held-session.json
```

### Offline admission witness

Use the retained V5 close-admission and opening-reprice case from the pinned
`tests/v5/test_v5.py`, with one eligible candidate and a settled $100,000
shadow balance. The candidate selection is an input. At the close, the V5
cash reserve and one-share feasibility checks admit a dollar intent of one
twentieth of equity. At the next open, size whole shadow shares from the
smaller of the dollar intent and settled cash at the raw open plus 10 basis
points. Seed the episode peak from the entry session's signal close. Its held
age is zero until the following close.

The pinned witness records the decision, the opening fill and the subsequent
close. Regenerate it from the separate legacy checkout with
`python -B tools/capture_legacy_admission.py "$LEGACY_CHECKOUT"` from `rebuild/`.
This is the retained synthetic V5 case. Historical selection, ranking and
the broader backtest remain separate qualification work.

### Offline ordinary cash dividend witness

Use a synthetic close with a positive USD per-share dividend for a security
on its ex-date. Each action has `kind: "cash_dividend"`, `security_id`, and
`cash_per_share`. Supply the aggregate rate per security and day. Entitlement
uses the prior-close share count even when the position sells at the open.
An ex-date buyer earns no receivable. Include the amount in shadow NAV on the
ex-date and keep it outside available cash. Use the canonical one-exchange-
session settlement lag. Already earned claims move to cash before the next
session's opening sizing, including when the position has been sold.

The result records `shadow_receivables` and `pending_dividends` by security.
When replaying the next adjacent session, carry both values into the prior
state as `receivables` and `pending_dividends`. Those values describe the
prior close's still-unsettled claims. A second run of the same frozen close
returns the same result. Provider event discovery, revisions, late claims,
and PAPER carry-forward require separate qualification.

Regenerate the reference with
`python -B tools/capture_legacy_cash_dividend.py "$LEGACY_CHECKOUT"` from
`rebuild/`. The synthetic scenario exercises the pinned V5 cash ledger and
admission sizing with the ex-date followed by the next exchange session.

### Offline Median-5 selection witness

Use a dated frozen cross-section with the canonical eligibility outcome,
certified momentum, recent return, volatility and durable score. Include
the previous four leadership score orders and the issuer keys of the held
book. Preserve the security-ID tie breaks. Select the raw-momentum leadership
set using the pinned top-decile rule, then apply the Median-5 reorder to the
first three names before filtering negative recent returns. Check issuer
conflicts and cooldowns at admission so excluded holdings and other listings
keep their place in the rank history. Select at most one security.

The witness extends the retained Median-5 rank-history case with an
issuer conflict and an ineligible row. Regenerate it with
`python -B tools/capture_legacy_ranking.py "$LEGACY_CHECKOUT"` from
`rebuild/`. The frozen features are inputs to this selection slice.

### Generate the ranking from retained prices

`python -B -m stocker_batch generate-ranking WINDOW.json > ranking.json`
compiles the ranking for one close without a database or broker connection.
The window uses `stocker.v5-ranking-window/1` and declares the closing
session, the prior four XNYS sessions' durable orders, the prior formation
flag, the held ticker-to-issuer map, and the security-ID keyed listings.
Include session-effective ticker, issuer, category, first and optional last
listing session, cooldown, and dated bars for each listing. Supply raw closes
as decimal strings, split-adjusted dividend-unadjusted signal closes as
numbers, and reported volume. A missing signal close or volume can be null.

Compute the production current-window signals from the 127 consecutive XNYS
closes ending at the declared session. Use the first 106 closes for momentum
and annualized sample log-return volatility. Use the last 20 sessions' raw
close times volume for liquidity. A history gap makes the listing ineligible.
Only listings with a current raw close are included in the ranking.
The output carries the same `stocker.v5-ranking/1` schema consumed by the
PAPER close. Keep the durable order even on a no-trade session when supplying
history to the next run.

The replay compares seven consecutive sessions with the pinned production
feature function and Wealth Core decisions. It extends the retained
production test's synthetic market and includes a short observed listing
history from its diagnostic fixture. Regenerate the reference with
`python -B tools/capture_legacy_ranking_window.py "$LEGACY_CHECKOUT"`.

### Acquire the first PAPER price windows

Run `seed-paper-prices YYYY-MM-DD UNIVERSE.json NEW_DIRECTORY` after the last
requested close's SIP delay. Supply a trusted `stocker.paper-seed-universe/1`
file with `securities` keyed by permanent security ID. Each row gives its
literal Alpaca `ticker`, `issuer_id`, `category`, `first_session`, and optional
inclusive `last_session`. Use one ticker and classification per security over
the requested interval and unique tickers across the file. For a universe with
a ticker reuse or changes that require dated identity data, supply retained
point-in-time windows directly to the bootstrap instead.

Read the 131 exchange sessions needed for five overlapping 127-session
windows. Download raw and split-adjusted Alpaca SIP bars once for the range,
including all pages, with symbol remapping disabled. Restrict each listing to
its declared dates. Require matching raw and split coverage, including current
bars for active listings on the five ranking dates. Earlier gaps leave the
listing ineligible until it has a complete lookback. Anchor each window's split
series to its last raw mark so future splits cannot change the units of the
saved signal close. The raw marks and volume stay in the original units.

Apply the same listing interval to directly supplied ranking windows.
Retain the current raw mark, but issue no signal unless the listing covers
all 127 sessions. A bar before the listing began cannot extend its history.

Publish the five dated bootstrap inputs and their acquisition identity
together in a new directory. Same-input reruns reuse the directory before
contacting Alpaca. A different request requires a new directory. This one-time
acquisition uses the market-data API and has no journal or order access.

Prepare a first PAPER close with
`prepare-paper-bootstrap YYYY-MM-DD PRIOR.json PRICE_DIRECTORY`.
The starting shadow book must be from the preceding exchange session and
have settled cash. The directory supplies the current price window and a
separate point-in-time window for each of the four prior exchange sessions.
The command rebuilds the durable rank orders, including any no-trade dates,
and emits a versioned `stocker.paper-bootstrap/1` package on stdout.
Pass `--formation-started` when the retained book had already formed before
the four replayed dates. The command runs offline.
For an empty account, use `prepare-paper-bootstrap YYYY-MM-DD PRICE_DIRECTORY
--cash-usd 125000` with the intended cash allocation in place of a starting
book file.

Use `plan-initial-formation BOOTSTRAP.json` to replay a cash-only decision
offline. A package prepared with `--cash-usd` can admit up to 20 names.
For a previously formed book that returned to cash, prepare the package
with `PRIOR.json --portfolio-initialized` to apply the one-admission limit.
The portfolio flag records whether the book has ever filled an entry.
The rank-history flag `--formation-started` still governs population readiness.
A package missing the portfolio flag must be prepared again for this replay.
Each intent binds one twentieth of the same closing NAV. Cash and whole-share
sizing are applied at the next modeled opening. This file is simulation output
and carries no PAPER approval.

Run `bootstrap-paper BOOTSTRAP.json PRICE_DIRECTORY` with the dedicated
PAPER journal and coordinator after the SIP delay and before the package's
target opening. The package's shadow positions must match the broker's
starting shares, the available cash must cover the seed, and the account
must have zero open orders. The command binds the account and first plan in
one journal transaction, then subsequent runs reuse that close. It installs
the dated price window for the following evening's refresh. A matching
existing window is reused, and a conflicting one blocks publication.
Use `bootstrap-paper BOOTSTRAP.json PRICE_DIRECTORY --check` to verify the
account, journal, coordinator, timing and any existing dated window before
launching. The check leaves the journal and directory untouched. Launch
rechecks the prerequisites.
Point `STOCKER_PAPER_RANKING_DIR` to the same price directory when enabling
the evening timer so its first refresh can extend the installed window.
The cold-start rehearsal exercises an empty book through preparation,
preflight, the first scheduled PAPER buy, and the next automatic close using
mocked market data and broker responses.

## First real-data close

Run `plan-alpaca-close YYYY-MM-DD PRIOR_STATE.json` against the isolated
planning database. The starting file contains the settled `prior` object
from the closing snapshot format. Use a completed XNYS session and allow the
15-minute historical SIP delay after its regular close. Check the adjacent
prior and target sessions with the existing pinned calendar.

Reject a starting state with unsettled receivables before contacting Alpaca.
Serialize starting-state decimals in canonical form so changes in decimal
formatting reuse the same saved result.

Fetch Alpaca corporate-action coverage and historical SIP daily bars for the
held equity symbols. Request all market-data action records processed between
the two closes, including incomplete records. Also query the read-only Alpaca
PAPER announcements route by ex-date for dividends, splits, mergers and
spinoffs. Check both the initiating and target symbols against the holdings.
The announcements check covers events such as a cash dividend processed on
its pay date after the ex-dividend session. The announcements route is
deprecated by Alpaca. This step requires a successful response from both
routes with no applicable records.
Require one bar for each held symbol and session in both the raw and the
split-adjusted requests. A paginated response, a missing bar, an action, or
a different split basis blocks publication. Freeze the exact raw marks and
split-adjusted signal values as `alpaca-sip-close-v2` inputs to the existing
held-position planner. Prior `alpaca-sip-close-v1` captures used only the
processing-date query and require a fresh qualification in a separate database.

Hold the target-session lock across acquisition and publication. A matching
published input and starting state return the saved plan before making any
market-data request. A different request for the same target session returns
a conflict. Commit the actual snapshot together with the plan under its
content fingerprint. Blocked acquisitions keep a reason and can be retried
when the data is complete. When the planner refuses a fully validated capture,
save its frozen input and blocked result in one transaction. Key the lookup by
closing session, starting state, predecessor and planner version. An identical
retry returns the stored refusal before acquiring data or running the planner.
A refusal leaves the target session without an executable plan. Run `init-db`
when upgrading an existing planning database to create the rejection journal.
This qualification uses GET requests to the Alpaca market-data and PAPER
announcements endpoints.

## Close-to-open simulator qualification

Run `plan-alpaca-close` with a settled test portfolio and a completed session
whose SIP close triggers one fractional exit. Seed the simulator's positions,
cash and opening quote independently. Run `simulate-open` for the next XNYS
session using the same database. The simulator consumes the saved plan by
session and journals the exact exit quantity and plan identity.

Stop the opening worker after the simulator commits the fill and before the
intent is reconciled. Repeating the close returns the original plan without
Alpaca requests. The restarted opening worker looks up the original client
order ID once and settles the intent without a submission. Verify one fill,
one cash credit, a zero sold position and an unchanged retained holding.
A settled rerun returns the stored outcome without another lookup or write.
CI uses fixed Alpaca responses. The read-only Alpaca qualification uses real
closing prices with test holdings and a simulated opening quote.

## Carry the shadow portfolio through a no-trade session

Bootstrap with `plan-alpaca-close YYYY-MM-DD PRIOR_STATE.json` in a planning
journal with no published close plans. Serialize the bootstrap check with
close-plan writes. An exact rerun of a saved seed returns the original plan.
On the next exchange session, run `simulate-open` for the saved plan, then use
`plan-alpaca-close YYYY-MM-DD` after that session closes. The date-only form
reads the immediately preceding qualified Alpaca close and the simulator's
`no_trade` receipt for its exact plan and opening session. It blocks before
any market-data request when the predecessor or receipt is missing, the
opening performed or attempted an order for the plan, or a simulator order
through that session is unresolved. The closing transaction shares the
simulator's account lock during this check and publication.

Advance from the committed shadow holdings, cash, price peaks and holding
ages. Preserve the prior review flags and full-risk controller mode. Update
the high-water NAV with the greater of the previous high-water NAV and the
last marked shadow NAV. Retain the full precision of fractional shares times
prices. Opening evidence gates the handoff and supplies no portfolio values.

Store the preceding plan ID in the new frozen input and include it in the
request fingerprint. A matching rerun returns the committed result before
fetching market data or calculating a plan. A different published input
continues to be a session conflict. CI runs two consecutive exchange sessions
with fixed Alpaca responses and verifies that the opening journal gates the
second close.

### PAPER no-trade handoff

Use `plan-alpaca-close --paper YYYY-MM-DD [PRIOR_STATE.json]` with
`STOCKER_PAPER_DSN` and `STOCKER_PAPER_COORDINATOR_DSN`. Initialize the PAPER
journal with `init-paper-db`. Its approval schema identifies PAPER mode
before the first broker account binding. Simulator opening and ordinary
Alpaca closing commands block against that journal, and PAPER closes require
the PAPER schema. Use the file only to seed an empty journal.
Run the existing `paper-approve` and `paper-open`
commands for the next session and exact plan. When the approved plan calls
for no trade, `paper-open` verifies the PAPER account with a read-only
account request. It commits the account binding and the no-trade receipt in
the same local transaction. The receipt records the session, plan, account
and approval. An identical opening rerun returns the saved outcome without
another account request. Keep unresolved local orders from authorizing a
no-trade handoff.

The next PAPER close uses the attached account and opening receipt. It
verifies the exact plan and approval in the shared coordinator before
reading market data. Recompute the preceding capture ID from its stored
frozen input and require it to match the plan request ID. A mismatched
snapshot blocks before carry-forward. Simulator receipts and PAPER receipts
belong to their own modes. Carry the frozen shadow state through the existing no-trade
rules and reuse the published plan on a matching rerun.

### Simulator full-exit handoff

Resume from one reconciled simulated sell when another holding remains in
the shadow portfolio. Require the preceding frozen plan, its original
simulator order ID, a matching full-share fill and a recorded zero position
at reconciliation. A missing, partial, conflicting or unresolved result
blocks before data acquisition.

Keep the previous shadow book intact in the frozen input. Capture the sold
symbol's raw open from the same SIP daily response as the closes. Require
positive session volume for the modeled fill. Include all previous holdings in
the action and price checks because the sale occurs after the previous close.
Record the opening price and sold symbol with the preceding plan ID before
computing the next plan. Use simulator evidence to confirm the exit and use
market data for its modeled economics.

The pinned `legacy-paper-v1` replay credits sale proceeds to shadow cash on
the modeled sale session at the raw open less 10 basis points. The sale
creates no dividend receivable. Retain fractional precision and remove the
exited holding before valuing the remaining portfolio at the close. This
held-position slice carries the exit in its saved history for future
admission and cooldown logic. Confirm that the saved post-sale cash equals the
frozen prior cash plus the modeled proceeds before carrying it forward. Check
the stored input fingerprint before a matching rerun returns the original
result without requesting data again.

### One-shot PAPER morning

Run `paper-morning` with the dedicated PAPER journal and coordinator. It uses
the current New York date and the XNYS calendar. It selects the published
Alpaca close for that opening, checks the frozen capture, and uses the
existing exact-plan approval and sell executor under the account lock.
The first 15 minutes of regular trading are the automated submission window.
After that window the command may reconcile an existing sell or record a
no-trade plan. It exits after one pass and reuses stored approvals and
completed opening outcomes on a rerun.

### PAPER host timers

On a dedicated Linux host, install the user units in `rebuild/deploy/systemd`.
The morning timer runs at 09:31 New York time and the evening timer at 16:16.
`paper-evening` selects the current exchange session and waits for the required
SIP data delay before it connects to the journal. The fixed evening trigger
also runs after the delay on early-close days. Both commands skip exchange
holidays and exit after the batch. A missed timer can start a recovery pass
when the host returns.

### Bounded PAPER recovery

The scheduled opening reconciles an earlier unknown approved sell before
considering today's plan. The scheduled close checks for an unknown approved
sell through its closing session. Both look up the original order and block
further work while its outcome is uncertain. A confirmed partial fill still
requires operator action in this slice.

The timers allow at most three attempts in 45 minutes, five minutes apart,
when a worker crashes or a transient failure needs another pass. A known
blocked or partial outcome ends the retry sequence. Late or incomplete SIP
bars can be retried before publication. A missed session that leaves a gap in
the journal requires a deliberate backfill of the missing close.

### First saved-plan PAPER buy

An approved plan can contain one dollar-denominated buy with cent precision.
The PAPER worker checks available cash and uses the same session approval,
submission claim and original order lookup used for a planned sell. A full
fill must belong to the approved New York trading date before it reconciles.
A partial or uncertain buy remains in the execution journal and blocks
continuation. This increment qualifies execution with a saved buy fixture.

### PAPER admission and shadow buy handoff

Use `plan-alpaca-close --paper YYYY-MM-DD --admission SYMBOL` for one
preselected, eligible equity. A starting file can still seed an empty journal.
The selection is explicit and part of the frozen capture. Check that the
admitted symbol has no broker position before sending a new buy. An existing
position blocks submission. Recovery still uses the original order ID.
A rerun without a
new selection reuses the published choice. The settled book
must have a vacant V5 slot, no exit in the new plan, and enough cash for the
canonical admission. Cap the PAPER order at available shadow cash and round
down to cents. Preserve full decimal intent for the shadow calculation.

The next PAPER close checks the original order, exact approval and claim,
full notional evidence and fill date before acquiring SIP prices. Size the
shadow purchase at the raw open using V5 whole-share sizing and the modeled
10 basis point cost. Seed its peak from the signal close and record age zero.
The following close advances that age normally. An unresolved, partial or
wrong-session fill blocks the handoff. An opening price that cannot fund one
modeled share also blocks this slice. Candidate selection and ranking remain
separate from execution.

Keep the broker share count from each verified PAPER buy in the frozen
execution metadata until the position is closed. The approval pins that
capture. A planned full exit uses the saved broker share count and checks it
against the current Alpaca position before submitting. The strategy still
credits the modeled proceeds on the shadow share count. Seeded holdings and
older captures without a recorded PAPER buy balance use their original exact
share contract. Sell recovery verifies the broker quantity in the approved
capture and requires a position of zero before carrying the book forward.

Use `plan-alpaca-close --paper YYYY-MM-DD --ranking PATH` to select from a
supplied `stocker.v5-ranking/1` snapshot. The snapshot covers the closing
session and the preceding four XNYS sessions. Its held issuer map and raw
marks reflect the book after any reconciled opening buy or sells.
The close verifies the opening receipts before acquiring prices or ranking.
It uses SIP opens to debit a modeled buy or credit modeled sales and ranks
against that updated shadow book. A sold security and its newly vacated slot
are unavailable until 21 subsequent exchange sessions have elapsed. The
ranked close uses recorded opening sales and preserves the permanent
security ID when it was in the sale day's ranking. The job verifies the holding
and selected candidate prices against SIP and publishes at most one admission.
An exit, a full book, or no eligible and affordable candidate leaves the
plan without a buy. The published capture binds the supplied ranking and
the exact order plan before PAPER approval.
It also keeps the four most recent durable orders and the formation flag.
Every ranked close advances this history, including exits and no-trade days.
Reruns reuse that decision before ranking or market-data acquisition.
Set `STOCKER_PAPER_RANKING_DIR` in the host's PAPER environment to consume
`YYYY-MM-DD.json` price windows in the evening job. Each
`stocker.paper-price-window/1` file supplies its session and security histories
in the same format as `generate-ranking`. The first ranked close can supply
`seed` with `orders` for the preceding four exchange sessions and
`formation_started`. Later runs use the saved history and the verified
post-opening holdings. A missing file retries within the existing timer
budget. A published rank and plan can be replayed after the source file is
removed.

Run `update-paper-prices YYYY-MM-DD DIRECTORY` after the SIP delay to
publish the next dated window from the preceding exchange session's file.
The refresh retains the supplied security identities and classifications,
keeps 127 exchange sessions, and appends one raw close, split-adjusted close
and reported volume per active symbol. Use a last listing session only when
the listing has actually ended. A missing symbol, incomplete response or
corporate action requiring a basis check blocks the refresh. An existing
dated file is read and returned before contacting the provider.
Confirmed cash dividends preserve the dividend-unadjusted price window.
A resumed PAPER close admits one ordinary cash dividend per symbol and
ex-date from Alpaca's ex-date announcements. Require the same initiating and
target symbol and CUSIP, a positive USD cash amount, an unchanged share ratio,
and a provider announcement ID and payable date. If a processing-date row is
also present on the ex-date, its terms must agree. Ambiguous, unidentifiable,
structural, and unproven earlier claims stop the close before publication.
If an announcement has a provider ID and no participant symbol, the blocked
outcome reports `ALPACA_ACTION_IDENTITY_UNRESOLVED` with that ID. This gives
the operator a record to verify while the close remains blocked.
Alpaca can publish a processing-date record on the actual payable date.
When the ex-date is earlier, check the immutable PAPER close for that exact
ex-date. Only a row with the same ticker, CUSIP, payable date, and amount as
the saved ordinary announcement can pass. It supplies evidence about the
existing entitlement and never accrues a second one. Load the capture once
per ex-date per run. A missing capture or revised term stops the close.

Freeze the confirmed evidence with the close. Credit entitlement on the
prior-close shadow shares, including a holding sold that morning. Add the
claim to NAV immediately and use the canonical one-exchange-session settlement
lag for shadow cash. Value and rank the book after the morning handoff with
that same cash and receivable treatment. Broker buying power still comes from
the existing settled cash check. On the next close, verify the exact saved plan,
reconciled opening result, and claims before carrying or settling them. A rerun
uses the already published plan without another data fetch or cash credit.
The settled bootstrap and simulator acquisition retain their existing action
guards.
Set `STOCKER_PAPER_REFRESH_WINDOWS=1` in the same PAPER environment to
refresh a missing window inside the evening job. It starts after opening
reconciliation and reuses its SIP responses for the close's quote checks.
Seed the first ranked close with a dated file before enabling refresh.
The inherited universe must represent the intended paper strategy.

Keep the unattended pilot off pending
[recovery qualification](#recovery-qualification).
For a PAPER pilot rehearsal, prepare the dedicated journal, coordinator
and first dated window on the timer host. Confirm the account with
`observe-paper`, then track the published close ID, next morning's client
order IDs or no-trade result, and the following shadow balances across
successive exchange sessions. The scheduled-cycle regression uses simulated
market data and broker responses to cover a crash after buy submission,
an unresolved partial fill, reconciliation by the original client order ID,
and the subsequent no-trade session.

Run `paper-status YYYY-MM-DD` on the pilot host to inspect a session. The
command uses `STOCKER_PAPER_DSN` for one read-only journal transaction. It
reports the account binding status, the committed plan's identity, shadow
balances and planned order sizes, and the saved opening receipt or orders
for that exact plan. Missing plans and receipts are reported as null. The
command works after the market closes and uses only the journal.

With the journal and coordinator in one PostgreSQL database, a single custom
format `pg_dump` contains their approvals, submission claims, and opening
intents at the same database snapshot. The restore rehearsal loads that dump
into a fresh database with `pg_restore --exit-on-error`. It starts with a
committed claim and an unknown sell, verifies the restored approved identity,
and recovers the original order with one lookup and zero submissions. Both
database settings point to the restored database during that rehearsal.

### Saved-plan PAPER order batches

Execute approved sells in symbol order, followed by approved buys in symbol
order. Each leg has a stable client order ID. A restart skips terminal legs
and looks up the first unresolved leg by its original ID. A known partial
sell can resume its confirmed remainder with `--resume-after` before the
worker advances to the following leg. An unresolved or blocked leg pauses
the batch. Keep a buy cash limit based on the balance seen before the first
buy and the cost of prior fills, even if a later broker read returns an older
cash balance. Use current broker cash as an additional cap for each buy.

For sell-only batches, the next close verifies all
approved sell legs and any confirmed terminal remainders through the final
zero positions. Each client order must have a claim for the same approval.
Capture the sold symbols' raw SIP opens in the same market-data response and
credit each planned full-position sale once. A missing or unresolved leg
blocks the close before market-data acquisition.
The last exit leaves a cash-only shadow book. A cash-only close without an
admission publishes its plan from settled cash without requesting quotes.

The units expect the checkout at `~/stocker-paper`, Python with the rebuild
dependencies at `~/stocker-paper/.venv/bin/python`, and the dedicated PAPER
bindings and database DSNs in `~/.config/stocker-paper/paper.env`. Keep the
environment file owner-readable. Seed the journal and configure the shared
coordinator before activating the timers. Run `init-paper-db` against the
dedicated journal when upgrading to the buy and batch commands so the order
journal includes the new order kind and per-symbol keys. A host running these
user timers without a logged-in session needs a persistent user manager.

```sh
install -d ~/.config/systemd/user
install -m 644 ~/stocker-paper/rebuild/deploy/systemd/* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now stocker-paper-morning.timer stocker-paper-evening.timer
systemctl --user list-timers 'stocker-paper-*'
```

### PAPER full-exit handoff

After a saved Alpaca close calls for one full exit,
use `paper-approve` and `paper-open` as usual. The next
`plan-alpaca-close --paper` requires the original planned sell to have filled
the exact approved share quantity with a broker order ID and a confirmed zero
position. Require the broker's `filled` status and a timezone-aware `filled_at`
that falls on the approved New York trading date. A sell recovered by its
original ID after a restart qualifies once reconciled. Partial, rejected,
wrong-session and mismatched sells block this handoff. A verified terminal
remainder qualifies once the linked orders prove the whole sale and zero
remaining shares.

Use the local PAPER account binding and journal, the exact approved plan and
its input fingerprint, and the coordinator's claim for the original order.
Check them before accessing market data. The close only reads execution
evidence. It does not call the broker's order or position endpoints. Use the
same SIP opening price, volume requirement and modeled sale proceeds as the
simulator handoff. A saved rerun reuses the frozen capture.

## Offline V3 cycle

### One prepared close

Use `v3_cycle.project(connection, raw)` in an offline database initialized
with `init-db`. Start with no published plans and an existing offline
Sentinel history. Supply a single synthetic JSON record with the prepared
prior V3 book, its peak NAV, the prior Sentinel checkpoint ID, the V3 market
and dated Sentinel measurements. The caller certifies the prior book and
measurements together. Check that the checkpoint ends on that book's date
and agrees with its peak. This test accepts no fresh controller reset,
modeled missed purchase, broker data or exposure override.

Advance the frozen V3 implementation once, including opening settlement,
splits, entitlements, exits, purchases and closing selection. Compute NAV
and drawdown from that result before advancing the existing controller.
Keep prepared breadth, rolling returns, stops, market and leadership inputs
as in the offline Sentinel comparison. They remain a separate measurement
qualification. Preserve the entire resulting V3 book, high water mark,
next opening, checkpoint and Core and bill fractions. The book records
admission dollars before any exposure adjustment. A receivable contributes
to modeled wealth without becoming a simulator cash posting.

Use the existing writer lock, checkpoint and projection journals. Retain
canonical input text for exact replay, including decimal strings. Refuse JSON numbers that
would lose digits before fingerprinting. Use decimal strings for such
values. Pin the
input and rule versions in the request ID and the request ID and complete
plan in the projection digest. Commit the plan and checkpoint together.
Reuse an identical projection without repeating either calculation. Refuse
a conflicting seed, damaged link or missing evidence. This Python API
produces an offline projection only. It cannot publish a PAPER order or
change the scheduler.

### One simulated V3 admission

Use the Python simulator with `v3_digest` set to the projection's
`plan_digest`. Under the existing simulator account lock, verify the exact
projection, frozen input, session and checkpoint before accessing the
order. Refuse an ordinary plan with this option. Neither an unqualified
simulator call nor a PAPER command can select this projection. A failed
selection must leave the correct retry available. A different valid input
for the same opening must record a dispute before another submission.
The existing hold permits reconciliation and prevents new orders.

Limit the fixture to one new security, no exits and positive exposure.
The simulator starts independently funded in the same capital units as
the shadow portfolio, with continuing positions and the bill sleeve
already aligned. Scale the one intended admission by Sentinel's fraction,
round down to cents and require available simulator cash for that entire
amount. Never credit a shadow claim or substitute another name. Price
and fill in the simulator only. Do not resize continuing holdings or
generate a bill order. This qualifies the incremental purchase only.
A full account allocator and exposure transitions are outside this test.

Use the existing opening journal, order ID, dispute check, cash debit
and reconciliation path. An unresolved result permits lookup only. A
settled retry returns the saved result without another submission.

### Next close after a simulated V3 purchase

Continue through `v3_cycle.project` with the new market and same-day
measurements, `prior_request_id` and `prior_digest` from the previous
projection. Do not supply a replacement book, peak or checkpoint. Require
the exact preceding plan and its target opening session.

Before advancing the book, hold the offline account lock and require a
reconciled simulated purchase. Match the original intent, order ID, fill,
new position, security, dollars, price and shares. A missing, unresolved,
rejected, disputed or inconsistent opening must leave the close retryable.
An identical committed close remains available without repeating settlement
or querying the simulator again. A competing input for that close
records the same dispute as a competing seed before recomputing V3.

Only the stored shadow book and new market feed the V3 opening. Settle
its prior dividend claim once and use the V3 raw opening, costs and
rounding rules. The simulator's price, cash and share balance never enter
the new book or Sentinel. Test a process exit after the simulated debit
and fill commit, recover by the same order ID, then close the session
using a different modeled opening price.

### Quiet mornings and full exits in the V3 simulator

At unchanged positive exposure, preserve continuing positions and BIL.
A morning without entries or exits needs a separate no-trade receipt
bound to its session and projection. Refuse missing, changed or disputed
receipts, unexpected orders and outstanding earlier work. A price change
alone cannot trigger a trade. Until explicit allocation changes are
supported, refuse a change from the previous Sentinel target.

For a full exit use the confirmed positive simulator position, including
all fractional shares. Keep the original intent after submission, including
when the account has gone flat. Recovery looks up its original ID and
never resizes from a later position. The next close requires the exact
intent, full sale, proceeds, reconciled receipt and zero remaining shares.
V3 sells its own modeled lot at the modeled open and credits the modeled
proceeds independently. A partial exit or an unexplained missing balance
cannot become a quiet morning.

### Multiple simulated orders

At steady positive exposure, collect full exits by security and new
admissions by slot. Refuse partial disposal of co-owned lots, unexpected
positions in new names and missing sale balances. Freeze every quantity
and dollar budget together in the simulator preflight journal under the
account lock before submitting the first order. Check the saved digest on
each retry. Use one stable order ID per plan and leg, with a separate
simulator batch kind in the existing intent journal. Preserve the original
single-order IDs, receipts and constraints.

Sell first in security order. Then buy in V3 slot order using posted cash.
Stop at the first unknown or rejected order. Resume by reconciling its ID
before continuing. A dispute permits lookup only. Never resend a completed
leg. A complete rerun reads the saved results. The next close requires
every expected intent, exact receipt, simulator fill and ending position.
A missing or contradictory record blocks the handoff.

### Sizing a simulated change of Sentinel exposure

For a change of target only, compute nominal weights with the existing
12-place allocation rule. Use continuing V3 shares at the frozen raw close
and the intended dollars for new entries. Aggregate continuing lots by
security. Exclude exits. Reserve the complement of Core for BIL and leave
unused Core weight in cash. A zero target holds only the defensive sleeve
and cash while the independent shadow book continues.

Value the simulated account at posted cash plus actual positions at the
simulated opening quotes. Apply the weights to this equity. Do not add
shadow receivables or shadow cash. Sell down to the target rounded down
to nine share decimals, then buy the incremental dollars rounded down to
cents. Process sales by security, then continuing names by security, new
entries by slot and finally BIL. Freeze the opening price and starting
buy balance or retained sale quantity with each leg. Refuse foreign
positions, ambiguous BIL identity, unavailable valuations and excess
allocation. This calculation alone cannot send an order.

### Recover a simulated change of exposure

Use the preceding checkpoint and approved close to select a resize.
Only the first attempt reads account equity and sizes the batch. Refuse
a known unrepresentable simulator purchase before selling. Before each
new submission require the frozen opening price and original position.
Commit the retained shares, proceeds and simulator fill together. Require
the exact proceeds or purchase price, quantity and ending balance on
reconciliation and before advancing V3. On restart recover by order ID,
including a crash after a partial reduction. A change requiring no
orders still needs evidence for the correct session.

At a continuing zero target, issue a quiet receipt even if Wealth Core
has activity. Require the account to have no stock exposure before the
quiet receipt and again before the following close. Keep the bill sleeve
untouched. Continue advancing shadow entries, claims and exits normally
and use the current shadow holdings when Sentinel restores exposure.
This path remains restricted to synthetic offline projections.

### Start an offline historical comparison

Allow a separate `historical` source through the V3 Python API in an
empty offline journal. Start with `checkpoint_id` set to `origin`,
positive cash equal to the starting peak, no ownership or pending
operations and no previous Sentinel rows. Allow the prior ranking window.
Use the first real close as the first controller observation. Treat the
absence of a preceding target as full exposure only at that origin.
A broken checkpoint link never creates an origin.

Bind the source to the input and saved historical projection. Require the
same source through every continuation and the same opening reconciliation
as the synthetic cycle. Keep the synthetic seed contract unchanged. Do
not create any PAPER authority, substitute a fictional predecessor or
include licensed inputs in CI. A historical comparison must report where
account execution stops independently of model agreement.

### Fractional opening prices in historical playback

Only for a historical projection, convert each cent-denominated purchase
budget into the greatest whole number of billionths of a share that fits
at the opening quote. Freeze the original budget, quote, initial position
and exact resulting debit in the existing batch journal before submission.
Leave the difference in posted cash. Refuse a missing quote or zero quantity
before the first submission. Require the original quote for each fill and
use the same batch recovery and close checks even for a single historical
order. Leave the synthetic simulator's exact-notional rejection in place.
This execution convention models discrete share precision. It confers
no authority to replace a missing price, borrow or invent a cash credit.

### Cash available to a historical admission

Use the V3 admission rule at the modeled opening for new stock orders at
unchanged positive exposure. A slot's scaled intended amount is an upper
limit. Apply the same cent floor to the lesser of that limit and remaining
simulator cash, in slot order. Keep the original limit, funded budget and
exact debit together. Use the frozen opening quotes for the proceeds of
preceding sales. A purchase cannot execute until those sales reconcile
for the exact proceeds and the simulator can debit posted cash. Count no
receivables, later credits or residuals reused by other orders. Refuse
an unfundable admission before sending the first order.

This differs from limiting a purchase at the preceding evening close.
A funded smaller purchase must retain the original chosen security.
This convention applies only to historical replay. Keep the independent
shadow calculation and the separate exposure-change calculation intact.

### Historical exit after two slots acquire the same security

A conversion can deliver a security the account already holds. If just
one slot exits, the historical simulator requires the fixture to supply
an account quantity for every slot in that security at this opening.
Bind those quantities to the plan and security. Require exactly the
shadow slot identities and positive quantities that sum to the entire
simulator position. Use the account's own lots from the acquisition and
conversion evidence. Never infer their proportions from shadow shares.

Freeze one aggregate sale and its exact retained quantity in the batch.
Missing, extra or inconsistent evidence blocks submission. Recovery uses
the frozen sale even after positions change. Require the retained position
at the close. Unchanged synthetic and PAPER paths gain no such authority.

### Terminal actions before historical orders

Before an admission the historical fixture must explicitly supply the
opening actions for that plan and session, including an empty list when
there are none. A terminal notice, cash acquisition or conversion on an
entry cancels it even when an opening quote exists. Remove it before
either ordinary sizing or a change of exposure. Never select a replacement.
Use only events effective at this opening. Freeze the affected identities
with the orders, including an empty batch, and compare them with the
following market before advancing. Recovery uses the frozen batch.
This does not modify the approved shadow book or enable PAPER.

### Settled cash acquisitions

Stage opening actions for each historical order batch. After the fixture
settles a cash acquisition, omit the terminated holding from both sales and
exposure changes without requesting its former quote. Block any residual
account position. A notice alone never erases an owned position. Settlement
alone posts proceeds. The order planner cannot credit them again. Check
the same terminated identities at the next close.

### Core budget on historical exposure changes

Preserve the allocations for continuing names. At a change of exposure,
cap new historical slots in slot order using shadow NAV less the continuing
value and preceding commitments. Apply Sentinel's fraction and the usual
downward rounding to these amounts. Leave the defensive weight alone.
An impossible continuing portfolio or an exhausted admission budget
still blocks. Keep the original strict synthetic allocation checks.

### Historical admission awaiting spendable cash

After formation, when no cent is available for an ordinary approved
purchase after sales and prior commitments, record a deferral in the
frozen batch. Bind the security, slot and original dollar limit to the
receipt. No order exists for that leg. An opening with only deferred
purchases is a confirmed no-trade opening. Do not defer a missing price,
a failed submission, a partial formation or an unknown outcome.

Pass verified deferrals into the next execution plan independently of
Wealth Core and Sentinel. At unchanged exposure, service the oldest first
from posted funds. A positive clipped fill completes that choice. A retry
of the same opening cannot spend later credits. Drop a deferral on exit
or termination without selling an unowned position. A resize supersedes
deferred limits and uses the currently owned shadow slots. Refuse
ambiguous identities or an unexpected existing account position.

### Historical entries sized from account equity

For a fresh purchase at unchanged positive exposure, use the prior
simulated account's closing equity divided by the 20 Core slots, times
the approved exposure. Floor to cents, then apply the posted-cash test.
This replaces the historical shadow-dollar limit. The historical fixture
must supply a positive account mark for this exact plan and preceding
close. Its equity includes valued claims and defensive assets. Only
posted funds and confirmed sales can pay for purchases.

Never infer account equity from the model or substitute morning prices.
A missing or mismatched mark blocks before orders. Save the resulting
limits in the existing batch so a restart never resizes a choice. Retain
deferred limits, the dedicated resize calculation and the independent
shadow and synthetic contracts. No PAPER or live account is a mark source.

### Read-only RC1 dividend qualification

From `rebuild/`, run
`python -B -m tools.qualify_dividends FIRST_DATE LAST_DATE SYMBOL [SYMBOL ...]`
with ISO dates and the isolated market data bindings. Use the literal tickers
for the interval, including positions sold since the ex-date. Save the JSON
privately for offline comparison. Each invocation takes a new observation.

Alpaca's market-data action dates select processing records. A dividend
earned in November can have a December processing date. Query all quality
levels from seven calendar days before the first date through 90 days
after the last. Keep only ex-dates in the inclusive requested interval.
Report records outside the unextended processing window separately by ID.
These bounds are a research sample. Even a complete response can omit
an unreported event or a payment outside those bounds.

Read up to 32 pages per symbol batch. Return evidence only after the
last page of every batch. Refuse ambiguous dates, unexpected symbols or
types, duplicate IDs and broken
pagination. Keep separate events on the same ex-date, including foreign
and special dividends, for identity and terms review. Record observation
time separately from effective dates. The output never establishes
historical availability, creates a claim, posts cash, changes PAPER checks
or authorizes an order.

### RC1 daily action evidence

For an offline RC1 simulation, acquire the relevant securities together
from Alpaca market data, using literal symbols and all action types and
quality levels. Use the same bounded processing window as the dividend
probe. A partial page, missing economic date or unsupported action on the
session blocks the observation. Never infer that a processing date is the
ex-date. This observation cannot prove timely publication.

Supply an independently reviewed listing for each permanent security ID
with the session, issuer, Alpaca asset UUID, literal ticker and CUSIP.
Reject ambiguous or stale identities. Resolve an effective action only
when both ticker and CUSIP identify the same dated listing. An earlier
CUSIP, a ticker match alone or an ID embedded in free text is insufficient.
Use no deprecated announcements in this path. Retain the existing PAPER
planner and its safety checks until RC1 qualifies for that environment.

Pass one ordinary USD cash dividend per security to the existing V3
settlement on the ex-date, with a unique provider source ID. Require a
positive rate and valid payable date. Block multiple components, foreign,
special, stock or due-bill terms pending review. Keep model claims separate
from the account. Neither this evidence nor a scheduled pay date can
increase the account's spendable cash.

### Post an RC1 simulator entitlement once

Opt in with a nonzero fixture UUID in the historical V3 close field
`action_account`. Carry the same binding through every close. Before each
opening, including a quiet one, call `v3_posting.prepare` with the approved
projection, the reviewed directory and any new confirmed credits. Require
coverage for holdings, pending choices and any owned BIL. Check the
prior closing ticker, issuer, continuity of retained listings and the
expected funded securities before consulting the provider. Keep BIL out of
the stock strategy. Bind the directory and normalized actions to the
opening. Reuse a matching preparation under the account lock without
downloading data or applying credits again. Compare the following close's
events with the exact prepared stock events.

Determine account entitlements using the positive shares held immediately
before the opening, independently of the shadow quantities. Retain claims
after sale. Only a simulated broker posting for the bound account, activity
ID, action ID, security and session can release a claim. Require a positive
amount and the exact new balance. Never spend a claim merely because it is due.
A new posting after preparation waits for the next observation. All updates
commit together in the offline journal. No broker write or timer is added.

Keep the exact gross entitlement and the actual posting separately. Accept
the exact simulator amount or, for an identified ordinary USD dividend,
the unique nearest cent to the aggregate account entitlement. Reject a
rounded half-cent tie, a zero credit or an unexplained deduction. Keep
older untyped claims and all merger proceeds exact. The dividend rule
cannot establish cash in lieu or an issuer's allocation convention.

Retain the provider UUID and full row fingerprint for each ordinary
dividend in a new captured opening. Check every reappearing ID against
its original evidence before a review, posting or publication, including
after sale or payment. This comparison covers the whole capture and
does not require the old listing to be tradable today. For earlier
openings without a row fingerprint, use the original dated listing and
the shared parser to verify the identity, ex-date, rate and payable date.
An automatic review must also account for a previously applied payment
that disappears while its processing date still overlaps. Stop on a
conflict and continue collecting daily evidence separately. No comparison
authorizes spending a claim or posting a broker credit.

Direct historical replay must also reject an action or activity already
credited in any committed opening, even if a claim loses its paid marker.
An identical retry of that same prepared opening still returns its original
evidence. When comparing an independently supplied position snapshot, apply
the same long-only and unique-position checks as a current account read.

[Alpaca's fractional trading guide](https://docs.alpaca.markets/us/docs/fractional-trading)
describes nearest-cent dividends. Its [PAPER rules](https://docs.alpaca.markets/us/docs/paper-trading)
exclude dividend simulation. Use the rule for offline fixtures only.
Leave unposted cash out of the broker balance and keep the independent
PAPER statement check exact.

### Confirm an RC1 simulator split

Handle forward and reverse splits on the ex-date for a continuing security.
Check the original and resulting identity and the direction and exact ratio.
Block unreviewed identifier changes, conflicting distributions and
unrepresentable terms. Split the existing shadow shares once in Wealth Core.
Keep prior valuation weights and split-adjusted signal units unchanged.

For a same-ticker reverse split that replaces a CUSIP, require a dated
independent review of both complete listings, the provider action ID and ratio.
Match the old listing to the preceding saved one and the new listing
to today's directory. Require the same permanent key, issuer and ticker.
Alpaca may also replace its asset UUID. Both UUIDs must be in the review.
The provider row must confirm the CUSIP transition on the
ex-date. Reject simultaneous renames, identifier reuse and competing
actions. Freeze the review with the opening and carry only the new listing
forward. This exception supplies no general authority to change identity.

For actual simulator ownership, require a confirmed position movement
for the same session, account, provider action and security. Match the
pre-action quantity and the exact new quantity at broker precision before
using the new position. Do not transform incoming purchases. A mixed
exit still requires lots in the new share units. Persist the movement
with the opening under the account lock, reject reuse of a provider ID
and never apply the ratio again on recovery. No implied cash in lieu.

### RC1 cash merger evidence

On the effective session require one modern cash merger record for the
acquired listing plus independent reviewed terms. Match the permanent
identity, ticker, CUSIP, date and USD rate exactly. Reject competing
records for that acquiree in the observed window even if their amounts
agree. An expected merger missing from the response also blocks. Keep
dividends distinct from merger consideration.

A confirmed position movement must remove the entire account holding.
Record the amount due using the original account quantity. A supplied
payment date is a lower bound. If absent, the effective date is the
earliest possible posting. Neither date posts cash. Require the same
separate broker activity evidence as a dividend. Use existing V3
termination, cancellation and vacancy rules in the shadow book. A
canceled pending purchase earns no proceeds.

A queued entry can retire before its first fill, including at the first
modeled opening. Require a dated reviewed listing, the same prior ranked
identity and close, and the verified cash merger. Confirm the original
asset and ticker have left the directory. Cancel that entry with no
movement, claim, proceeds or opening quote. A previous leader still earns
its verified terminal return. Keep the existing parent and settlement
checks for owned positions.

### RC1 stock and mixed consideration

Require matching reviewed terms and independently dated successor identity
for an exchange. Check the old and new CUSIPs, exact ratio, cash component
and effective session. This simulator step covers one acquired security
per successor and whole-share delivery. Use the same reviewed rule
for both books, either floor with cash in lieu or nearest with ties up.
Block overlaps with pending entries, conflicting successors, an unfunded
deferred source, a concurrent exit or resize and unresolved residuals.
Never substitute an opening quote for missing payment terms.

For delivery into an existing position, require funded source and target
holdings and an exact match to the current successor listing. Neither
side may be awaiting an exit. Reject a concurrent action or rename of
the successor. Require the receipt to confirm the successor's previous
quantity and the resulting total alongside the newly delivered shares.
Add only the new shares. Compute the cash claim on the source alone.
Keep the separate shadow slots. A later partial sale still requires
the plan-bound account lots described above.

Require a confirmed source removal and exact successor delivery for an
account position. Apply the exchange once across all owned shares, then
record consideration and fractional proceeds as one pending amount. Keep
the required posting separate. Carry the new listing into the next session.
Wealth Core applies the same reviewed terms to its independent holdings.

### Dated RC1 ticker transitions

Retain the permanent security key and account position across a pure
ticker change. Require the saved previous listing, an independent dated
review of the transition and one corroborating provider name change.
Match both literal symbols, issuer, asset UUID and unchanged CUSIP.
Query both symbols together. A processing date alone cannot prove the
effective date. Block reused symbols, competing identities and actions
under the old symbol on the transition day. Retain the evidence and
verify the closing mark uses the new ticker. Changing the ticker is
neither a sale nor a new position. Identity changes require separate
review. No rename can be inferred from similarity of company names.

### Independent RC1 PAPER discrepancy check

Read the isolated PAPER account without placing orders. Compare an
independently recorded account, session, cash balance, dated positions
after known movements, and reviewed activity fingerprints to a fresh
snapshot. Confirm the configured account before reading positions or
activities. Require an active USD account, no open orders, a current
New York session and a complete, duplicate-free day of activity.
Reject any missing, changed or extra posting or position even if the
market feed was quiet. Never infer identity from a ticker alone.

This is a diagnostic. The observation covers one session at a time.
It cannot discover an ex-date omission before evidence appears at the
broker, or prove there was no change between calls. It cannot authorize
an opening, mutate a trading journal or release cash.

### RC1 cash reconciliation against actual activities

Keep broker cash qualification separate from simulated settlement.
Start from a bound, independently recorded prior closing balance and
reviewed gross entitlements. Require a complete successive session,
unchanged or independently explained holdings and a one-to-one reviewed
link from each actual activity ID to a claim. No matching by free text
or by dollar amount alone. Require posted USD amounts, exact symbols
and dates, and an independent review of the activity type and amount.

Allow one gross dividend or merger credit per claim and one independently
reviewed tax debit for a dividend. A correction must reverse the exact
previous component before replacement. Do not allow a duplicate activity,
over-withholding, unresolved tax or reversal on another claim. Compute
the new cash from the prior balance and these signed postings and compare
to observed cash. A missing credit stays outstanding. This check covers
days without intervening trades or unrelated cash activity. Unexplained
records require review and cannot become buying power.

### Offline 300-session RC1 start

Use precisely 300 consecutive completed XNYS closes ending on the
requested date. Use frozen dated equity histories keyed by permanent
security ID, separate raw and split-adjusted prices, categories, issuer
keys and listing intervals. Never bridge a missing bar by compressing
dates. Exclude short histories from rankings until the existing ranking
window qualifies. Record snapshot and survivorship limitations separately.

Build the 41 recent leadership observations needed for the 40-session
return, applying each cohort to the following session. Retain four
previous durable rankings for Median-5. Use total-return SPY only for
the regime calculation. Seed the existing historical V3 projection from
cash, before any simulated purchase. No synthetic prior holdings, shadow
performance, account state or pre-existing Sentinel decisions. Incomplete
calendar coverage, leadership marks or regime inputs stop the run.
This research entry point reads supplied data only and never trades.

### Replay a completed RC1 shadow session

Given a frozen historical V3 plan and session, prepare independently
reviewed action evidence, run only the simulated opening and submit the
next historical close to the same offline journal. The simulator holds
fixture cash, opening prices and prior equity. Use the journal's own
opening events and account binding. Require the previous plan ID and
digest and a reconciled opening or a recorded no-trade morning before
advancing. Reuse matching preparation, receipts and the cached close on
retry. A blocked or unknown morning leaves the closing chain unchanged.

Use this orchestrator for read-only market rehearsals in a disposable
database. No broker order access, scheduling or promotion to PAPER.
Record where identities or prices depend on later snapshots. Replaying
a historical response cannot establish pre-open availability.

### RC1 universe classification

Use Alpaca's active US equities excluding OTC. Preserve the listing UUID,
literal ticker and exchange. Trading and fractional permissions belong
to execution. Reject duplicate symbols and IDs before looking up any
mapping. A display name is not an identifier.

Use OpenFIGI v3 US listed equity mappings, translating a ticker dot to
a slash only in that request. Require one unambiguous combination of
composite FIGI, share-class FIGI and both type fields. Preserve the
existing strategy's typed inclusion pairs for common stock, depositary
receipts, partnerships, REITs, royalty trusts and closed-end funds.
Exclude other resolved types. Treat absent, ambiguous, foreign or
incomplete mappings as unresolved. A provider error or an invalid batch
is not an exclusion. Do not trust a prefix of a damaged response.

Send public ticker jobs only to the fixed HTTPS mapping endpoint.
Pace the free service and optionally use OPENFIGI_API_KEY. Reject
redirects and incomplete responses. Keep all broker credentials out
of this request. This module has no order authority.

### Persistent RC1 OpenFIGI cache

Freeze one normalized Alpaca inventory per observation day in the
offline planning database. Keep a dated reference to each mapping.
Reuse resolved inclusions and exclusions under the same policy and
the same UUID, ticker and exchange. Do not refresh a listing because
its display name or trading permissions changed. A disappearance and
return, changed identity or unresolved decision requires a fresh lookup.
Retry a valid unresolved mapping on the next day. Never turn a transport
failure into a mapping decision.

Serialize refreshes independently of order processing. Commit each
successful group once, preserving partial progress across outages.
An incomplete refresh exposes its known listings and missing count for
diagnostics only. Do not silently reduce the universe used for new
rankings. Reruns use the same inventory and request only missing groups.
Completed dates are immutable and can be read with both services down.
Do not fill historical holes with current answers.

### Build RC1 inputs from the native catalog

Use `python -B -m stocker_batch refresh-rc1-universe YYYY-MM-DD`
after `init-db` in the isolated planning database. For a fresh New York
date verify the configured Cloud PAPER account and read the active asset
list. A completed retry uses neither provider. Report mapping counts
separately from ranking eligibility. Unresolved listings cannot enter
the stock selection pool. A partial transport batch blocks new rankings.

Join by Alpaca UUID and require the same ticker, exchange and an
independently dated interval covering the session. Preserve the
strategy issuer key `SID:<UUID>` and the existing common-stock candidate
tag for all accepted pairs. Keep the actual OpenFIGI types separately.
Use the same join for the 300-session origin and subsequent rankings.
Block a missing eligible panel or an unresolved held identity. Do not
splice prices from an earlier owner of a ticker into the current history.

The previous offline rehearsal read membership, eligibility, issuer
keys, first observations and dated ticker ranges from the Dell export.
New observations can now supply the first three directly. Price coverage,
dated identity intervals and adjustment breaks still need independent
evidence. A current mapping cannot prove historical membership. The
caller supplies aligned Alpaca price and volume histories, SPY, and
dated corporate action evidence including CUSIPs and reviewed deal
terms. The prior rehearsal used legacy code to calculate Sentinel
breadth and check SPY signals. Qualify these inputs independently before
promotion. No Dell credentials, execution journal or holdings are
required for a new offline origin. No change to the PAPER scheduler.

### Reuse explicit warrant exclusions

OpenFIGI can return a null share-class FIGI for an equity warrant.
For the exact pair `Equity WRT` and `Warrant`, allow a null share class
only for exclusion. Still require a valid composite FIGI, the requested
US equity ticker and a single consistent mapping. Never infer a warrant
from the spelling of the ticker. An incomplete candidate, a conflicting
answer or a missing mapping stays unresolved.

This changes only the treatment of previously unresolved observations.
No accepted type, existing resolved answer or stored record changes.
Keep the current eligibility policy version and let the ordinary next
observation retry previously unresolved listings.

### Dated observations of listing continuity

Keep the first observation of the current uninterrupted run of the same
Alpaca UUID, ticker and exchange in each saved inventory. Advance it from
the preceding inventory once per day. A missing XNYS session, disappeared
listing or changed identity starts a new interval. A weekend or exchange
holiday alone does not. Classification retries have no bearing on the
observed price interval. For inventories predating this field use the
inventory date itself, never the date of a carried mapping.

For a panel built solely from our observations, discard bars before that
interval and keep gaps in place. Use the same dated catalog for the
observation and the panel. A later inventory cannot authorize an earlier
close. A cold start with no earlier inventories needs independent dated
evidence or an explicitly separate snapshot experiment. A current
symbol and a long price series alone do not establish continuity.

### Price boundaries from Alpaca actions

For a frozen RC1 research window index the complete retained action
responses once by literal symbol. Retain both sides of mergers, renames
and distributions. Do not use a current ticker to stitch predecessor
returns onto its successor. Ignore cash dividends for this calculation.
Keep verified same-symbol splits when the change in adjusted versus
raw prices matches the declared share ratio to within 0.05 percent.
Cut through the economic date for other structural events or an
unexplained change in price basis. Do not bridge gaps to verify a split.
A conflicting or undated history must be reviewed.

Use the first paired bar after these cuts within the independently
established listing interval. Keep gaps. A historical snapshot experiment
may instead measure the effect of the cuts on an as-of price capture,
but cannot establish ownership for an unobserved day. Keep this separate
from book settlement and from the classification of a current security.

### Native Sentinel breadth for RC1

Measure the updated Wealth Core shadow holdings once per close. Use
their current split-adjusted marks, peaks and ages. Keep current marks
at full precision and round lagged equity observations to binary32
before computing returns, as in the retained research. Green requires
drawdown above −7.5%, a positive 21-session return and, from age 63,
a positive 63-session return. Red requires drawdown at or below −10%
and a negative 21-session return.

Estimate market-adjusted peers from the 252 returns ending yesterday.
Use total-return SPY and at least 120 aligned changes for each fit and
each correlation. Keep gaps in place. Compute each pair once. Rank
correlations of at least 0.145 by descending score, breaking ties with
the first observed ticker, first session and security ID. Count the
holding itself and at most three peers. Damage means drawdown at or
below −10%, a 21-session loss of at least 3%, or at least half the
group red while the holding is not green. An empty book yields zero
for both fractions. No broker portfolio, sector or legacy module is
an input.

Count distinct ownership slots even when a merger leaves two lots
of the same security. They share a price series and residuals, but
retain their own peaks and ages. Reject duplicate slots or conflicting
marks for the same security. In a peer tie between two such lots
preserve ascending slot order.

### Compute the daily RC1 Sentinel inputs

For an offline start retain 41 leadership levels, the last leader
prices and the marked NAV. At each following close consume the newly
advanced shadow day exactly once. Retain up to 40 NAVs and 19 counts
of completed stop exits. Compute returns only when the specified lag
is available. Include today's completed stops in the 20-session count.
Carry the first peer ordering key for each owned security across renames.

Use 254 consecutive XNYS dates through the close for SPY total-return
levels and matching owned split-adjusted histories. Exclude today's
move from the peer calculation. Use today's move in the SPY regime.
Require an exact match for each held ticker, issuer and signal mark.
Use only the ranked population to choose the next leaders and price
the previous leaders even if they fall out of the rankings. Missing
leader marks or missing owned identity stop the measurement.

### Native historical close in the offline journal

Start a fresh rehearsal with `rc1_universe.warmup(..., native=True)`.
The seed carries the warmup leaders and trailing SPY levels. Supply
`rc1_signals.capture` output to `v3_shadow.replay` thereafter. Remain in
that mode for the entire history. Retain prepared-input replays for
comparison, and never mix the two modes. The native branch is confined
to offline historical inputs.

Use the previous plan digest to bind measurement state. After checking
the opening, advance Wealth Core once. Compute Sentinel inputs from
that result inside the projection transaction, then save the rolling
state with the plan and the observation with its checkpoint. Reuse the
frozen projection on a matching retry. A failed measurement cannot
publish either a new controller checkpoint or a closing plan.

### Independent pre-open filing alerts for held securities

For offline RC1 qualification search SEC EDGAR current reports over the
31 calendar days ending on the day before the simulated opening. Search
the root forms 8-K and 6-K, which include amendments. Mixing root forms
with amendment filters can silently return only amendments. Check the
server's actual query, date range, shard completion and hit counts.
Never interpret a partial search as a quiet day.

Search the public market once per phrase for warrant dividends, warrant
and rights distributions, spin-off dividends and special dividends.
Match the returned issuer CIKs locally against independently identified
issuers. Keep the accession, issuer, filing date and matched phrases.
Group exhibits with their filing. A hit is a reason to review possible
terms, never a payment, a trade, a proved ex-date or a change of shares.
The search covers specific wording and forms. It cannot prove the absence
of events or when a filing became searchable. Historical responses are
retrospective evidence only. Do not send portfolio identifiers or broker
credentials to the public service.

### Cross-check distributions before the simulated opening

For a reviewed session, supply the dated listing scope and independently
confirmed ordinary USD distributions. Compare both directions with the
Alpaca ex-date observation, including rate and payment date. An explicit
empty review is different from no review. Any unresolved distribution
(including rights or warrants), changed scope or conflict stops preparation
before claims or opening receipts. Bind the review to the frozen observation
so a retry cannot discard or replace it. Earlier offline fixtures without a
review remain usable for simulations only. Filing search hits are not
confirmed distributions. No automatic filing lookup or trading authority.

### RC1 closing price capture

After the SIP delay, collect literal-symbol raw and split daily bars for
eligible names and BIL, and total-return SPY. Use 300 XNYS sessions at
startup or one new session for a daily update. Preserve gaps. Require both
price domains to cover identical dates and complete benchmark and bill
coverage. Record raw volume and the final session's opens for shadow fills.
Keep identity decisions separate from the ticker observations.

Save each verified batch independently under the private capture directory.
Bind its dates, symbols, feed version and content digest. Resume at the
first absent batch. An incomplete run cannot return a full capture.

### Dated provider evidence for a fresh RC1 origin

A current ticker or a run of daily prices alone cannot establish historical
identity. For the optional online origin, validate a dated security identifier
at or before the first required ranking session. Use only active classified
stocks with the same Alpaca UUID, symbol and exchange at acquisition. Two
read-only sources may establish the earlier identity.

* A standard expired US call must name the same underlying and deliver
  exactly 100 shares of the same asset. Match its unadjusted root, encoded
  symbol, expiry, strike and positive closing mark on the expiry session.
  Use the latest completed monthly expiry at or before the required date.
  These are historical reference records only. No derivative valuation,
  permissions, positions or trades enter the strategy.
* A dated cash dividend can instead link a literal ticker to a security
  identifier (CUSIP). Require a valid checksum, a unique association in
  the interval and a fresh lookup by that CUSIP returning the same active
  stock, UUID, ticker and exchange. Reject conflicting identities.

Cross-check each interval with positive official closing prints from the
stock's exchange on every exchange session, with symbol mapping disabled.
Keep only intervals with contiguous literal raw and split-adjusted SIP prices.
Apply the existing corporate-action and price-basis checks. Refuse to bridge
renames, mergers, unexplained changes or missing dates. Conflicting saved
observations override a proposed extension. Preserve short histories as
short. Do not rewrite any dated inventory or synthesize observation days.

This is corroborated evidence for a current-universe rehearsal. It cannot
recover delisted constituents or establish a historical investable universe.
Stocks without adequate identifiers or auction records may be underrepresented.
Retain the evidence and counts for review before any operational use. Existing
independently reviewed intervals and ordinary daily collection remain separate.

### Rolling a classified RC1 price panel

Start from observed listing intervals or a separately reviewed historical
interval bound to the exact asset, symbol, exchange and opening snapshot
date. A first observation today never certifies a ticker's earlier history.
Build the native 300-session origin and keep that same panel for the
following close. Append one session at a time. Cut continuity at identity
changes, listing gaps or action boundaries. Do not manufacture a missing
held price. Reuse ranking prices when constructing Sentinel inputs.

The separate 300-session import and collection commands can also seed a
new journal directly. Use the same dated [formation](rebuild-formation.md)
reader for those 41 observations. At collection, record the original
listing start for each series whose screened history starts after the
first measurement. Only when its original interval could reach that
measurement, retain the original bars and boundaries for the origin.
Bind these inputs to the panel digest and reproduce its screen before
seeding. Without proof of a continuing leader, refuse a missing return.
Leave the corroborated listing universe and its coverage rules unchanged.

Discard these extra inputs at the next ordinary close. Existing published
origins continue to use their recorded plans. A previously collected but
unpublished origin missing that evidence must be recollected in a new
journal before it can seed a book.

A current total-return SPY series can retroactively change yesterday's
level on the ex-date. Request the previous and current marks together
and chain their return to the saved level. Never mix two adjustment
bases when computing the overnight change. Stop a held position's
continuation on an unexplained price break or an unreviewed split.

### One dated Alpaca action capture

Request the modern market-wide corporate action feed by processing date.
Include the seven-day prior and ninety-day future overlap used by the
opening check. Divide long periods at year boundaries, exhaust each page
and reject incomplete results, duplicate events and records outside their
requested interval. Freeze each complete range in the private capture
directory. Use the same captured records for price history boundaries and
the held-symbol check. An opening outside the capture's dated coverage
cannot use it. An empty provider result does not prove there was no event.

### RC1 offline evening collection

Use `collect-rc1-close YYYY-MM-DD DIRECTORY` in the isolated planning
journal after the exchange close and SIP delay. Refresh the classification
once and use the same directory for prices and actions. For the first
close, an optional `--intervals PATH` supplies reviewed listing evidence
with a reference, a closing date and the asset identity and first proven
date for each covered UUID. All other listings use their own observed
continuity. Never treat today's directory as a 300-session history.

Store one rolling panel for the next close in the offline database.
It contains only the screened histories, continuity and SPY levels.
Retain the immutable source batches separately. A repeated collection
reuses the saved result before opening a network client. Require the
same origin evidence and consecutive transitions. Do not advance over
a missing journal decision or unresolved simulated opening. Refuse a fresh
start without enough independently dated listings before requesting prices.
Collection cannot authorize orders.

### Publish a collected RC1 shadow close

In the offline database, `project-rc1-close YYYY-MM-DD ACCOUNT` uses the
current screened panel. Supply `--cash` only at the origin. ACCOUNT is a
nonzero simulated account UUID. The first publication seeds simulator cash
in an unused journal. Later publications require the prior reviewed plan
and matching simulated opening, including its confirmed actions. Use
the saved raw opens, split opens and closing marks, including BIL for
the simulator only. Mark available account value separately from shadow
wealth. No fill or broker balance can change Wealth Core or Sentinel.

Bind the projection and account mark to the collected panel digest in one
transaction. A repeat must return the exact published plan without ranking
or network access. A simulator result never authorizes a PAPER opening.

### Completed-session rehearsal

Use `rehearse-rc1 YYYY-MM-DD ACCOUNT DIRECTORY REVIEW` after the SIP
delay for a completed day. REVIEW is an independent DistributionReview
including the listing scope for this opening. Confirm the native predecessor
and session, then use the same dated feed batches for the simulated
opening and evening. Publish the prepared quotes and action evidence in
one transaction before the simulator can use them. Pin that preparation
to the prior projection and review. Never substitute a different opening
after interruption. A blocked or unresolved opening stops the rehearsal.
This retrospective command cannot establish pre-open availability, place
an Alpaca order or provide a receipt for PAPER.

Bind the daily SIP quotes, benchmark and corporate actions to the
simulated opening as one digest at preparation. A retry after preparation
and before collection must recover those exact batches from local files
before attempting any further simulated fills. A missing file, different
content or missing digest stops recovery. Restore the original files to
resume. Never replace a prepared batch with a fresh download. A standalone
collection must honor the same pin. After collection use the saved panel,
and after publication use the saved result. This applies to new rehearsals.
Finish any already prepared session under its original version before
upgrading the offline journal.

The review file may include a `settlement` object. Its `postings` array
contains simulated receipts in balance order, using the same Posting
fields and dividend rules as the offline journal. Bind the complete
settlement to the review before preparing the opening. Omitting it keeps
the original review fingerprint. A payable date alone releases no cash.
An interrupted opening can resume only with the original receipts. Use
the independent shadow book and the native Sentinel measurements at every
close, including sessions with a simulated payment.

During simulator recovery, reconstruct each split or merger from the
shares held before any opening movement. Require one confirmed movement
per held source, keyed by the registered provider action ID. Recheck
the exact split quantity or full removal, and any successor delivery and
prior balance, using the original rounding rule. Reject unmatched,
duplicate or missing receipts even when the final balances agree.
Dividends and unheld positions cannot authorize a movement.

Compare merger terms and reviewed split changes with the dated reviews
saved at preparation. When a prior listing is available, require a split
review for a changed asset UUID or CUSIP and match both dated listings.
Check each saved successor against its review and any existing listing.
Require a saved successor for a delivery to the simulated account.
Older cash mergers and unheld sources need no successor record.
Before resuming an interrupted opening, compare
the saved review and settlement receipts with the independently pinned
review supplied for that session. Rebuild the ordered action terms from
the original pinned capture on both assessment and retry. Match the
provider IDs, events, payable dates and acquisition fingerprints before
using the opening, even when the saved cash claim agrees with the journal.
Keep the existing evidence format and
the exact-only treatment of older untyped dividend claims. Verification
cannot change positions or post cash.

For splits, supply `settlement.movements` and any reviewed
`settlement.split_changes`. A verified same-ticker reverse split may
carry the prior price window to a replacement asset UUID only on the
confirmed ex-date and the same exchange. Retain the permanent strategy
key for ranking, holdings, leadership and Sentinel while tracking the
current Alpaca ID in the catalog. Require continuity again on later days.
An unreviewed change, collision or gap cannot inherit the old listing.

Keep raw valuations in current share units. Daily SIP bars captured on
the ex-date can have equal raw and split prices even though yesterday's
saved signal is in the old units. For a confirmed split on that basis,
multiply incoming signals by the share ratio and carry the scale forward.
An already adjusted pair must pass the existing price basis check without
a second adjustment. Preserve past observations, peaks and entry signals.

For a stock or mixed conversion into a funded existing holding, supply
`settlement.reviews` (ReviewedDeal records) and confirmed movements.
Require the source to have left the active directory, the original signal
scale to match the frozen prior close before booking movements, and the target to have an uninterrupted
listing. Only the exact reviewed acquisition can preserve the acquirer's
own price history. A later conflicting record still stops the replay.
Do not splice in the source's history or request a nonexistent source open.

Check recurring conversion and cash-only takeover IDs against the complete
capture before posting any cash, resuming a prepared opening or publishing
the next panel. Use the original opening's registered provider UUID and
full row fingerprint. Store cash-only fingerprints separately from the
terms to keep older openings readable. For earlier cash-only claims,
reapply the original dated review to the captured row using the same
parser and require the original listing, effective date, amount and
payable date. Earlier reviews cannot prove unstored provider metadata.
Compare the family and full row even if a date moved or neither symbol
still appears in the portfolio. An identical repeat is harmless. A change
holds the new decision for review and leaves the earlier opening intact.
Keep collecting the daily evidence independently.

Follow the [terminal leadership rule](economic-audit-399-remediation.md).
A departing leader earns its final contractual consideration per share,
using the successor's current raw close and the source's prior signal
scale. Use that mark once for yesterday's leaders. Never rank the retired
name or use account lot rounding or actual cash payments in that return.
Keep both ownership slots for breadth and mark only delivered shares and
posted cash in the simulated account.

For a one-for-one stock merger of **unheld** prior leaders into a new
listing, a manual review supplies one `settlement.leader_exchanges` entry
per departing leader. Each entry names the provider action UUID, a review reference,
the previous session's source Listing and today's successor Listing.
Match each source to its prior asset, ticker and price basis. Match both
CUSIPs, symbols, terms and effective session to the captured actions.
Require one current, eligible successor identity with a traded raw close.
It may reuse a retired ticker. Never transfer its predecessors' history.

Before committing the simulated opening, reject missing, duplicate,
conflicting or ambiguous evidence. Freeze each verified final price
with that session's rehearsal. Only yesterday's leadership calculation
may use it, once per predecessor. Use the successor close in the prior
signal units. This review cannot authorize any trade, move holdings,
substitute for a held conversion or choose tomorrow's leaders.

When no exchange reviews are supplied, the same-day rehearsal may resolve
this specific case from the frozen action batch. Normally require unambiguous
one-for-one terms, same-day processing, effective date and payment,
and a newly observed successor. Reject additional terms, conflicting
actions on either side and incomplete reviews. Use the read-only Alpaca
asset endpoint once per distinct CUSIP to confirm that the old UUIDs
are inactive and the new UUID is active. Match the symbols and US equity
class as well. A reused ticker alone cannot establish identity.
Reject any response containing `error` or `errors`. Check the actual
New York date before lookup, on receipt and just before committing a new
automatic confirmation. If the session date has changed, roll back the
opening. An already committed confirmation remains usable on restart.

Store the matched identities, event IDs and actual UTC confirmation time
in the rehearsal transaction with the marks. An interrupted opening reuses
that decision. The confirmation time shows when Stocker had the evidence.
Processing dates and retrospective lookups cannot prove that the terms
were available at an earlier close. This rule cannot supply a distribution
review, settle a holding, post cash or approve a broker order.

#### Legal completion before first trading in the successor

For unheld leaders only, recognize a pure one-for-one exchange on the
first traded successor session when its processing and payment coincide
there but legal completion came earlier. Preserve all three dates. Require
the exact stock-only schema, distinct valid identifiers, a single legal
date for the delayed legs, and no competing event from completion through
delivery. Reject any overlap with holdings or queued purchases.

Require sealed observations for the changeover and the prior close.
Check every exchange session strictly after completion and before delivery
against the retained published receipts, always including the prior close.
The original eligible listings must have traded through that close, the
successor must be absent, and the sealed prices must agree with the prior
panel exactly, including signal scale and volume. Require the new listing to trade on delivery and the old assets
to be absent. Confirm the actual action terms independently by a fresh
scoped lookup and confirm the old and new identities as inactive and active
respectively during that New York day. Bind the action fingerprints and
receipt digests to the confirmation and terminal price evidence. A prepared
restart must check the same transition without repeating the lookup.

Leave manual terms and offline catch-up unable to infer a delayed
transition. Keep each departing leader in its original denominator for its
final return. Carry no predecessor history into the successor. Leave all
ownership and trade rules unchanged.

### Rehearse the account orders for a native projection

Translate a verified native projection in the execution layer. Pin the
session, source digest, account, dated ticker and asset identities, posted
cash, fractional balances, prior closing equity and the valuation source.
For new fractional PAPER resizes, including the first opening and account
handover, use the [verified prior close](rebuild-paper-inputs.md) for
account valuation. A sale specifies shares and a purchase specifies a dollar
ceiling. An unexpectedly high sale price cannot increase that ceiling.
Unused cash remains in the account. A subsequent authorized purchase can
use it. Cash alone never triggers a new purchase or a rebalance. Preserve
the same allocation calculation as the simulator when Sentinel changes
exposure. Keep the intended remaining shares for each reduction. On
unchanged exposure, leave continuing positions alone, sell full exits
and size ordinary dollar entries from prior account equity and exposure.
Never sell a continuing lot as part of another lot's full exit. A mixed
exit or deferred admission requires reviewed account detail. No estimated
proceeds are spendable. These proposed legs alone do not create an approval.

### PAPER reduction mechanics

Keep one sell journal for both full exits and reductions. A reduction
requires an approved plan and a strictly positive retained amount.
Before sending require the starting position to equal the proposed sale
plus the retained shares. Persist both amounts before the broker call.
After a fill require the actual position to equal the retained shares
plus any unfilled part of the approved sale. Recovery must keep that
same target. A terminal partial fill may resume only the unsold portion
of the original sale. Previously issued full exits retain zero shares.
These mechanics alone do not make a simulation executable.

### RC1 PAPER rehearsal handoff

Build an execution preview from the verified shadow decision and dated
account inputs. Include the proposed reductions and starting balances in
the same fingerprint as the account and decision. In a broker-double test,
exercise the existing approval, submission claim and execution routines
with that preview. Check the actual asset UUID during the existing asset
request and require the original balance for increases as well as sales.
This preview is deliberately ineligible for the operational plan loader.
It cannot be approved from the CLI or selected by the morning timer.

### Reconcile a PAPER rehearsal against account activity

Require the approved preview, its journal account, the submission claim for
each leg and the final order receipts. Match each broker fill activity by
order ID, symbol and side. Sum distinct partial executions to the exact
quantity and weighted price in the final receipt. Check the starting
balance, the retained amount, dated asset IDs and all final positions.
Reconcile gross trade values in cents per completed order, then pass the
remaining actual postings through the existing independent cash review.
Unexplained fees, rounding, partial orders or replacement chains require
review. A repeated calculation produces the same statement. It never
changes the account, marks an opening complete or credits simulated cash.

### Cross-journal formation check

In CI use isolated planning and PAPER test databases. Compare the native
20-slot formation and its simulated receipts against an independently
filled broker double using the same prices and initial cash. Interrupt
after a middle submission, reopen the journal and require one lookup of
that accepted order. Compare exact security IDs and fractional quantities,
cash at the broker's cent precision and the succeeding no-trade decision.
A different fill price or later receipt must never change the shadow book.
A fixture pass qualifies that scenario only.

### Optional RC1 shadow evening

After an offline origin, `rc1-shadow-evening` selects today's New York
session. Skip exchange holidays and weekends. Require a completed close
plus the SIP delay and the independent review in
`STOCKER_RC1_DIRECTORY/reviews/YYYY-MM-DD.json`. Use an absolute directory,
a simulated UUID in `STOCKER_RC1_SHADOW_ACCOUNT` and the isolated planning
database. Keep PAPER journal DSNs out of this service. A missed session
requires explicit replay. Never silently fill gaps or assume no distributions.

The example user units under `deploy/rc1-shadow/` are separate from
`deploy/systemd/`. They run the offline rehearsal only. They are disabled
by default and do not qualify the host for unattended execution. Verify a
persistent user manager, durable storage, clock, restart and missed-run
behavior on the proposed host before scheduling. Keep the existing PAPER
timers off for RC1.

### Local RC1 recovery

The [local backup and recovery procedure](rebuild-local-backups.md) adds optional independent capture, verified consecutive simulation replay and a local restore drill. Collection must continue when the model or an order is blocked, subject to market access and storage. Preserve unresolved evidence and keep the original review requirements. The separate replay job performs the previously manual catch-up only from complete dated observations. The backup job has no authority to enable trading or overwrite an installation.

### Scheduled RC1 retries and alerts

The optional scheduler wraps the same simulation as `rc1-shadow-evening`.
Keep the manual command available for supervised recovery. Start attempts
from 16:16 until strictly before 17:00 New York time on the wake date.
A late persistent wake cannot roll into another session. Skip non-sessions.
The underlying exchange-close and SIP checks still apply. On December 16
the independent review arrived locally at 16:19:37. Allow up to nine
attempts five minutes apart, rechecking the wall clock before each attempt.
The deadline limits starts. Never interrupt a publication to meet it.

The staged evening uses the [automatic reviewer](rebuild-automatic-reviews.md)
for supported sessions. Retry only a missing dated review, a pending daily
receipt or a transient read failure for listings or market data. Reuse the
same journal and frozen inputs. Never authorize an order, retry an uncertain
opening, or treat an invalid review as absent. An unexpected result, invalid binding, clock reversal,
exhausted window or failure to complete must surface as a nonzero exit.
Report a fixed local alert with the date, attempt and a safe reason to
standard error. Never print an exception, payload, credential, DSN or
account identifier. Service supervision must also flag startup failures
that occur before Python can report. The separate optional recovery timer can
retry missed collection and invoke the same ordered offline replay engine.
A remaining evidence gap or conflict requires operator investigation.

### Late price history corrections

Compare the economic dates returned in today's action capture with the
retained price interval, even if the processing date is in the future.
A previously effective structural break with usable bars on or before it
makes the old history unsafe. Block the new publication for review. Never
revise an earlier decision in place. Ignore a break already cut from the
series. For a reported historical split, check only the adjacent pair on
the ex-date against its ratio. A missing or incompatible pair cannot
justify keeping the pre-split data. Cash dividends keep their separate
distribution review.

### Sentinel account transition check

Exercise a continuing Core holding through a 100%, 55%, 0%, 0%, 100%
exposure sequence in one disposable PAPER journal. Hold the test price
constant to isolate sizing. Recover the first reduction after acceptance,
check the retained shares and BIL increases, require a no-trade receipt on
the second defensive morning, then check the return to Core. Reconcile
activity and cash at every step. These forced exposure targets test order
mechanics independently of Sentinel's decisions.

Also check a formation balance that cannot be divided evenly into twenty
cent-denominated orders. The unallocated cents must remain as cash in
both journals after recovery.

### Conflicting listing evidence at the RC1 origin

An outside interval can supply dates before the first inventory or cover
a missing observation. It cannot override a recorded disappearance,
ticker reuse, rename or exchange change. At the first close, compare
extensions of the known interval with the frozen inventories in that
range. A stored inventory day must contain the exact UUID, symbol and
exchange. A date with no inventory is distinct from a missing listing
in an inventory. Reject contradictions before any price or action
request. Do this once for the initial capture. A retry reuses its pinned
result, and the ordinary daily roll still uses observed continuity.

### Inspect RC1 listing coverage without acquiring market data

Run `rc1-history-coverage YYYY-MM-DD [--intervals PATH] [--details]`
against the offline planning journal. Use the same identity checks and
earliest required date as the initial collection. Report the 300-session
price start separately from the 167-session span needed for the first
of 41 overlapping ranking windows. Count short histories separately
from unresolved classifications. A recent listing can be legitimately
short. The minimum of 25 is only a computational lower bound.

The details option lists each short identity and its earliest supported
date to help find the missing evidence. The report cannot provide that
evidence, establish price coverage or approve a plan. Never refresh the
inventory, read credentials or fetch prices in this command.

### Partial records at the first close

A reviewed interval file may include an `observations` array of dated
Alpaca identifiers from partial inventories. Each record supplies
`session`, `asset_id`, `ticker` and optionally `exchange`. Include their
source in the file's reference. Use these rows only to challenge a
claim. A different owner of the symbol, a different symbol for the ID
or a conflicting known exchange within the proposed interval blocks
the start. An earlier record outside the interval is compatible with
a later change. Neither a match nor an omission in a partial list
proves continuous ownership. A split alone cannot prove it either.

Compare on the first collection and in the offline coverage report.
Bind the observations to that capture for recovery. Preserve the
fingerprint of files without observations and reject ambiguous UUID
keys before a second spelling can overwrite the first date.

### RC1 dashboard snapshot

From `rebuild/`, run `python -B -m stocker_batch.rc1_report YYYY-MM-DD`
with the isolated planning DSN. Request the expected completed close
explicitly. Use one read-only, repeatable PostgreSQL snapshot. Require a
matching latest panel, publication, simulator mark and verified projection
and checkpoint. Never silently substitute an older day. Treat blocked
output as unavailable, including when the next collection is unfinished.

The snapshot contains only selected shadow quantities, prices, planned
entries and exits, Sentinel measurements and reasons, the latest simulated
equity, and evidence identifiers. Prices are raw closing marks. The curve
shows up to 40 shadow NAV marks. Candidate entries are shadow allocations,
not account orders. Do not export connection strings, account identifiers,
raw journals or broker payloads. Keep the snapshot private. Rendering it
must never acquire prices, advance a close, approve a plan or contact a broker.
