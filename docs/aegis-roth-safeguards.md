# Release 5.7 — held Roth execution safeguards

See [the 5.15 update](aegis-roth-paper-pricing.md) for the price basis and
inventory refresh that supersede the original simulation assumptions.

This is the execution policy rehearsal after the [account observation](aegis-roth-observation.md).
Use synthetic, independently supplied inputs only. The owner requested the assumption
that proceeds of completed sales can be used on the same day. That assumption
applies only to a simulation. It is distinct from a verified agreement or
live authority. Leave the installed engine, observation, dashboard, market
collection, NAS receipts and trading prohibition intact. No broker adapter,
submission, credential, journal binding, activation switch or schedule here.

## Scope and controls

Use an immutable, typed opening plan with synthetic account and mandate,
close and opening dates, exact accepted market lineage, intended holdings
and asset identities. Pin its digest independently of the account observation.
Require a held, healthy host, no incident, independent current and recovered
publication, a fresh regular XNYS opening (09:32 inclusive to 09:45 exclusive
Eastern, host and observed clocks within two seconds), active unrestricted USD
Roth, fractional trading, 1x limits, no other automation, no unknown obligations
or pending transfers and exact agreement with an independently reconciled
inventory. Unknown inputs, contradictory evidence and stale snapshots hold.
A seed replay cannot substitute for the first independent market close.
Check identity, capability and fresh prices for each affected asset. Do not
infer account authority from a successful market-data request.

The execution boundary evaluates already chosen legs. It cannot add a name,
change exposure, alter the shadow, or dispatch a trade. Match long holdings
by symbol and immutable asset identity, with bounded positive share quantities.
Never sell more than the starting inventory. Require the full sale group
to reconcile before sizing any buys. Cumulative inventory, net fees, cash,
buying power and each sale identity must agree. Require both balances to
reflect the net change, even when ordinary dollar tolerance could hide an
unposted credit. Exclude prospective proceeds, expected dividends, pending
credits and borrowing. A posted net sale is already included in cash.
Use each sale once. Include it in eligible funds only in the explicit
posted-proceeds exercise. Settled-only is the conservative alternative.
Deduct known commitments once and take the lower of eligible funds, observed
cash and buying power. Apply the existing fractional allocator, one dollar
per-buy headroom and rounding reserve. Reject clipped, omitted or partially
funded groups. Respect retained marked exposure as well as new gross purchases,
both by Wealth Core versus BIL and across the whole portfolio. The ceiling is
the smaller of approved simulated capital and unlevered account value.
Before a sale, apply the accepted raw closes to fresh original holdings to check the
proposed exposure. These marks confer no spending power. After all fills,
repeat the check on retained holdings and observed cash net of fees.
Cap checks apply to purchase plans. An exit-only plan cannot increase risk.
No real capital limit is created. Use Decimal and reject ambiguous inputs.

## Restart and recovery exercise

Canonicalize equivalent decimal amounts without rounding. Reject excess
precision. For a synthetic plan lacking shadow entry slots, sort equities
by symbol and asset ID, with BIL last, before fingerprinting, funding,
issuing or recovering identities. The first-opening reader retains its
own permanent-ID and entry-slot priority. Before beginning a rotation
require enough settled resources for the entire group and reserve under
settled-only policy. In the posted exercise, use the floor of gross sale
marks solely as an optimistic feasibility bound. Never issue buy intents
against this estimate. Require a completely refreshed inventory after
the latest fill and reconfirm actual net posting and capacity separately.

Use a disposable PostgreSQL journal exclusively for simulated openings.
One account writer, one immutable claim per account and opening, stable
intent identity and commit before a simulated response. No arbitrary retries.
Claim all legs in one stage atomically. Require the immutable plan and
the earlier journal's exact sale identities, shares, fees and proceeds
when progressing from sales to purchases. Keep each simulated opening
contiguous after its predecessor. Rebuild remaining cash and holdings from
the prior starting inventory plus confirmed fills. A dividend, corporate
action or other unexplained change requires separate reconciliation.
Recover lost identities by lookup against the pinned original plan.
A crash, inconclusive lookup, partial fill, rejection, cancellation, duplicate
identity or conflict cannot create a new intent. Preserve UNKNOWN and resolve
only the original identity against exact evidence. An incomplete group
prevents progression. Recheck before each simulated claim. Block a later
opening while earlier work remains unresolved.

Use one UTC timeline for plan observations and normalized fills. An
unexplained pre-issue timestamp stays unconfirmed. To reconcile broker
clock skew, require separate evidence of acceptance for this request
and broker identity, the observed clock offset (at most two seconds),
and local receipt time. Verify issue, acceptance, fill and receipt order
after mapping onto UTC. A subsequent claim's evidence must be observed
at or after every correlated receipt of the preceding stage, including
after a restart. Preserve the correlation evidence. No automatic
subtraction of the allowed clock skew.

A contradictory result for a known identity or an assigned broker ID
persists an incident before returning failure. Preserve the original
receipt. Block all later claims for the implicated account even after a
restart. A missing lookup, malformed request or unknown request ID does
not create an incident. Once a broker identity has been assigned, a
complete receipt with an overfill, a short terminal amount or a new
purchase fee is contradictory evidence even when it cannot satisfy the
original order. Store that report separately from the accepted receipt.
Continue to accept exact duplicate receipts and
reconciliation of unresolved original requests. Release an incident only
by independently reviewed evidence matching its original terminal receipt.
Keep both the incident and the review.

An expired rotation, canceled partial fill, rejection, missed opening,
or non-trade adjustment can converge at a fresh opening only with a
separate reviewed recovery tied to the preceding and current plan hashes.
Require all original orders terminal, preserve cumulative canceled fills,
and confirm the exact remaining fully settled cash and holdings. Apply
independently identified dividends, fees, cash in lieu and splits once,
in effective order. Record the review and activities atomically with the
new opening. No historical purchase is reissued. An UNKNOWN or still-open
partial cannot be resolved by a recovery certificate. Review digests and
clock records are independent synthetic inputs, never live authority.
This does not migrate or
replace a real journal. Strategy, broker permissions, capital and fresh
execution evidence will need separate live review.

## Private simulator recovery

Exercise one account per in-memory, versioned image. Include the approved
synthetic capital and inventory, dated plan and mandate evidence, exact
request IDs, cumulative responses, clock evidence, reviewed adjustments
and conflicts. A broker identity collision across two simulated accounts
leaves a local incident on each side. Each image contains only its own
order evidence and an external-collision flag. A committed intent without
a response is UNKNOWN regardless
of whether an attempted submission can be proved. Do not record credentials
or introduce any broker, installation or Shared archive interface.

Replay the immutable history in order into a freshly initialized empty
disposable database in one transaction. Require the account and image digest
from outside the image, validate the canonical bytes, recompute identities
and compare the resulting positions, receipts, incidents and recovery state
with the source. Legacy disposable schemas lack the evidence to restore and
are rejected without migration. The source remains the only simulator writer.
Permanently fence every restored database against claims and mutations.
Each simulated writer uses a fresh read-committed transaction and acquires
a shared table lock before checking the fence. A restore holds the exclusive
lock through commit. A concurrent claim for another account must either see
the committed fence or keep the restore from acquiring an empty destination.
Permit read-only matching of every original terminal receipt, remaining cash
and holdings against independent synthetic evidence. A missing response,
unsettled activity or unresolved incident cannot count as matched.
This exercise cannot establish actual broker state or authorize a live
restoration, even on a complete match.

## Installation and qualification

Install a standalone, versioned, administrator-owned offline package at
`C:\ProgramData\AegisMaxRoth57v2` with read and execute permissions for
AegisSvc. Preserve the original Roth57 package. The second revision adds
the isolated recovery module alongside the guard, exercise and journal.
No service loads the package as an execution adapter.
Use a new fixed-parent staging directory and publish by rename
only after complete verification. Refuse replacement of differing content,
a different revision or unexpected files. An identical retry is safe.
Leave incomplete staging inert and preserve prior releases. Do not start a
task or run application code with administrator privileges. Validate the exact
installed bytes against the reviewed offline qualification. Exercise
synthetic cash formation, rotations, adverse fills, crashes and conflicts
with isolated storage and no broker credentials. CI must run the safeguards,
journal and Windows package tests. A favorable result always remains held.
Live wiring and any use of actual unsettled funds require separate review.

The package is an offline library for the pinned rebuild runtime. It is
inert until explicitly loaded. For a local qualification, mount or copy
the verified payload under `aegis_ira/` beside the recovery kit's
`stocker_batch/` in isolated scratch. From that directory run
`python -B -m aegis_ira.guard_exercise` using the pinned dependencies.
The exercise has no input and emits only a case count and hold flags.
Run the journal tests only with the disposable PostgreSQL fixture.
