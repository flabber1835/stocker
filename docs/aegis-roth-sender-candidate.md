# Roth order sender for independent review

## Boundary

Keep the installed reader, broker.live refusal, existing paired simulator
and production credentials unreachable from this candidate. The sender
owns one irreversible handoff and subsequent lookup. It cannot select
a position, approve a transfer, create capital, grant trading authority,
cancel an order or authorize a sibling. The only included adapters are
an in-process broker and an isolated PostgreSQL qualification store. Use
no real network path, keys, unattended tasks or deployment imports.

Keep a separate namespace for this work. The future host must independently
establish exclusive account control, stable replayable instruction order,
current settlement, complete activity and transfer evidence, fresh asset
and account checks, a recovered pre-send checkpoint, a live-specific
mandate, approval, release identity and a protected stop. Those are
prerequisites for a separate design, installation and owner decision.
For offline review use the held guard and a verified original plan to
derive only the first instruction in a stage. The test store must never
be used for a funded account. A database with a pending request cannot
be used to test another order on that account.

## One handoff

* Bind the exact account, opening, immutable plan, stage, original request,
  symbol, asset UUID, side, size, client ID and body. A client ID alone
  cannot identify a size revision. Derive orders from the existing
  decimal sizing rules. Use only the regular-session simple market DAY
  intersection of the [retail order API](https://docs.alpaca.markets/us/reference/postorder)
  and [fractional rules](https://docs.alpaca.markets/us/docs/fractional-trading).
  Send exact buy notional in cents or sale quantity to nine places.
* The caller's held evidence must pass the existing guard. In the
  exercise require explicit zero commitments, settled funds and no use
  of unsettled proceeds. A sale that depends on uncertain reinvestment
  must stop before delivery. Feed the sender a separately pinned
  immutable instruction. Verify the full binding, a prepared channel
  bound to the account and the final stop and time checks.
  The approval includes the absolute UTC cutoff. Validate funding
  before the marker, rejecting prior sale credits and any rotation that
  needs sale proceeds. Limit the exercise to a cash-funded initial
  purchase or a sale with no dependent purchase. A held simulation
  flag can never function as a real mandate.
* A first delivery needs a durable write-once attempt recorded and
  committed before any POST. Serialize competing callers at the account
  boundary. Keep the marker through loss of the connection, process,
  response or a final check. A failure after marking permits lookup
  only. A single guarded handoff owns the prepared request. Include
  elapsed monotonic time from the initial observation through handoff,
  including database time. Enforce the earliest of the original validity
  limit, caller cutoff and placement window. For an initial purchase also
  enforce the [full basket's fresh-start deadline](aegis-roth-formation-window.md)
  before marking and through handoff. Keep the caller's original cutoff
  in the sealed instruction for lookup. Do not retry or reconnect.
  Treat a failure during marker commit as uncertain even when the
  database cannot confirm the commit. A held result describes a local
  precondition only. It can never establish absence of a prior attempt.
  Accept response creation, submission and fill times only within
  the two-second broker clock tolerance of the attempt and observation.
  Apply these bounds to actual status updates and terminal events as
  well. A scheduled expiry is a future deadline.
* For lookup, reload the original binding, verify the same account and
  query only the original [client ID](https://docs.alpaca.markets/us/reference/getorderbyclientorderid).
  A timeout may mean the order already reached the market.
  [Alpaca's timeout guidance](https://docs.alpaca.markets/us/docs/working-with-orders)
  gives no permission to resend. A 404 or empty body never proves absence.
  No response may delete the attempt or turn a lookup into another POST.
* Decode only bounded successful JSON with matching order, account when
  present, request, position intent and execution semantics. Refuse
  inconsistent or unsupported evidence. Keep raw responses and exception
  contents out of diagnostics. A matched response is an observation
  only. Preserve uncertainty after errors or lost replies. No fill fee,
  balance or settlement can be inferred from an order response.
  Persist the last validated observation in the same disposable ledger,
  under the original marker and an exclusive row lock. Check every
  subsequent response against that stored record even after a restart.
  A caller-supplied prior must agree exactly with the stored record.
  Store the latest response time and any actual terminal and update
  timestamps alongside the observation. An omitted field must not erase
  the previous value. A terminal instant is fixed and the update time
  and local response time cannot move backwards.
  Bound a late-reported terminal instant by the first terminal receipt
  plus the clock tolerance. Only updates observed on a terminal state
  bound that instant. An earlier update of an open order does not.
  Preserve the earliest update as an upper bound on creation and
  submission, even if those timestamps are supplied only on a later read.
  Reject any regression or change of broker identity and keep the
  earlier record intact. Treat an ambiguous observation commit as
  unknown. Keep this store out of deployment and include the sender
  and transfer study explicitly in offline CI and branch coverage.

For repeatable exercises use synthetic UTC readings paired with
deterministic monotonic ticks. Independently inject local delays across
the marker, verification and final handoff. A cold calendar or slow
database in a real timing qualification must still consume the budget.
The candidate starts measuring monotonic time on entry and also checks
the age of the supplied account and inventory timestamps. A future host
must measure continuously from the first account request. The exercise
assumes one intact store, with no out-of-band writes or parallel copies.

## Shared order checks in offline exercises

Use the Roth order codec as the single owner of the ordinary equity
response fields, permitted origin, position intent, and facts that can
be verified from one response. A correction to the simulated history must
pass the same checks as the original reply. Apply them to POST replies,
lookups, paired history, lost-order comparisons and explicit receipt
records. Do not import the review sender into an installed package.
Validate the broker order ID against the bound asset and account when
interpreting any observation, even an unfilled acknowledgment from an
archive. Restoring a normalized observation skips raw HTTP decoding.

When supplied, expiry must cover creation, submission and any known
execution. An update must cover those events and any supplied terminal
time. Compare exact UTC instants through nanoseconds, including a fill
time supplied as separate evidence. Creation and submission can appear
in either order. A cancellation, expiration report or update can arrive
after scheduled expiry. Reject malformed or contradictory metadata
without assuming absence or allowing another purchase. Preserve existing
rules on omitted fields, nullable legacy values and partial fills.

The review sender still checks receipt times, earlier observations and
the session calendar. The paired ledger keeps its own fees and partial
fills. Sharing row validation does not add a second submitter, merge the
two ledgers, persist additional chronology or give either LIVE access.

## Sealed first opening in the disposable paired ledger

The second exercise prepares the entire first cash-funded basket in
`aegis_sender.opening`. Keep the single-instruction exercise intact.
Use the paired dispatcher as the only owner of sequence, durable attempts,
fees, observations, confirmation and the account lock. Never reset the
one-instruction ledger between names or maintain two competing attempt
records. Use only the existing in-memory HTTP exchange, daily-fee
protocol and disposable PostgreSQL. Neither exercise supplies a network
adapter, credentials, a scheduler, installation or LIVE authority.

Start with a separately verified, cold-read first-stage checkpoint and
the independent original plan. Pin its exact anchor, market, test account
number and BIL identity, binding, ordered requests, fractional bodies and
session cutoff outside the worker. This digest is a comparison against
trusted test inputs. It cannot authenticate a caller or replace a live
mandate. Require a validated buy-only formation with no prior positions
or commitments and the entire capital in matching settled cash and buying
power. Even a binding allowing posted proceeds has no sales here.

On each step reconstruct the plan from that original archive. Reject a
different order, size, claim, account or market. Use the paired ledger to
derive the only permissible next request from the contiguous filled
prefix. Compare the encoded purchase with its pinned instruction before
the existing final gate and time proof. The caller cannot choose a symbol
or skip ahead. Retain the earlier per-step deadline and the basket's
remaining-order veto. Require the driver's explicit UTC reservation on
every step, including the final comparison. Its end is exclusive. An
absent or malformed deadline stops the opening. Lookup without a
reservation stays separate. Scheduling and request reservations remain
the outer driver's responsibility.

Require the two independent histories and complete transfer, funding
and inventory checks through each handoff and final confirmation.
For this exercise compare the original stage even when all purchases
have filled, and verify its continued availability across that last
account read. A successful order reply alone cannot authorize a sibling.
A changed pin or lost checkpoint stops further purchases. A committed
attempt remains lookup-only across restart even without access to this
archive. Use the existing journal-only pending lookup for that case.
A lookup cannot clear a durable stop. A cold restore remains fenced.

Qualify 19 stocks plus BIL, a full 20-stock book plus BIL, recovery
between names, competing workers, an operator stop, missing transfers,
lost replies, stale evidence, changed bytes and loss of the checkpoint.
Require an exact final inventory comparison and an independent restore.
Keep these cases in the required offline run and coverage measurement.

## Later openings in the same offline sender

Keep the first basket seal unchanged. For a later, adjacent session use
the same paired ledger and sender for sales, purchases and ordinary
no-order confirmations. The existing admission checks still own the
claim. Require a verified cold checkpoint of the newly claimed stage
before sealing it. The caller must supply the original plan, independent
predecessor anchor and expected side (sell, buy or idle). Check the
predecessor and its exact bytes at sealing. A new session follows its
confirmed predecessor. A purchase funded by a sale instead follows the
sale stage of that same plan. Never advance an uncompleted rotation into
another day.

Bind the new seal to the complete account and policy binding, plan,
market archive and its predecessor, side, session cutoff and ordered
wire requests. Include the plan even for an empty stage. Rebuild only
the current group from the staged evidence. A rotation's sales and
purchases have separate approvals. Require the recorded rotation proof
and use reconciled quantities, fees and gross proceeds for the actual
purchase amounts. A sale response alone cannot supply this authority.
If the supplied sale record conflicts with a confirmed receipt, commit
a proceeds review hold before recording any replacement claim. Preserve
it through a retry, reconnect and checkpoint restore. This includes
changes to identity, timestamps or the breakdown of gross amount and
fees that leave the same net amount. Keep the independent journal check
for every claim and replay.
Use the ordinary daily ledger checks on every step, including the exact
terminal receipts, original archive and filled prefix. The independent
approval must be retained across a restart.

Pass the existing eligibility callback through unchanged. When the plan
needs permission to reuse proceeds, check that permission at admission,
again on each fresh handoff and again after recording the attempt. Never
infer permission from cash, account configuration or an earlier approval.
Keep the same unknown-transfer stop and per-step UTC deadline. An
attempted request stays lookup-only. A change of phase, approval or
checkpoint cannot authorize a second attempt.

Confirm the exact ledger phase under the same checkpoint check and
time limit, including a sale recorded as rotation, a sale without buys,
a purchase and an idle day. For an idle day require an explicit empty
stage, the complete unchanged journal and the paired comparison. Permit
no order request. Keep exceptional quiet recovery separate. Preserve
the simulator-only transport, cold restore fence and LIVE refusal.

## Qualification

Test the prepared sender against an in-memory exchange, including a
valid fractional purchase and sale, failed binding, stale evidence,
clock changes, competing attempts, a stop during preparation and after
commit, process loss before and after delivery, missing or contradictory
lookup, and an accepted order whose response disappears. Require one
POST at most, including after reconnecting to the disposable ledger.
Reopening an uncertain instruction can never authorize another purchase.
No tested outcome authorizes LIVE or changes the installed system.
