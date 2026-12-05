# Alpaca evidence lifecycle and scoped recovery

Decision: 2026-12-04, before implementation. The owner requests one coherent
implementation of the additional Activity SSE, cash revision, custody and EOD
readiness cases found after PR 674. This is software qualification and PR
publication. It does not install or activate this candidate, enable LIVE, alter
Wealth Core, or grant new broker mutation authority.

## One lifecycle, existing owners

Execution owns broker evidence. The current account-bound activity traversal,
transactional native ledger, command journal, immutable plans and independent
readiness projection remain the owners. No second book, reconciliation service,
background poller or global readiness boolean is introduced.

A complete observation may establish only the facts it actually contains.
Recoverable interruption and absent economic fields are typed pending evidence;
contradictory identity, amounts, references or retained history are structural
refusals. Unsupported capabilities are explicit and inert. Pending is never
zero, a completed fill, a vanished order, settled cash or permission to trade.

Use one typed execution exception vocabulary and a dependency-free versioned
preparation-wait wire contract. Runtime scheduling and the existing activation
owner pace retries. No nested retry service is added. A retry retains the last
committed activity cursor and the original decision, authority, validation expiry
and exchange cutoff. Restart cannot extend a financial window. A finite stream
must complete before its batch or cursor is published; partial reads are thrown
away. Ordinary malformed payloads retain structural refusal.

The current executed FEE/CAT record lacks net_amount. Neither an optional schema
field nor zero qty/price establishes zero cash. For the qualified owned PAPER
stream, an otherwise valid cash envelope missing its amount can be observed
again while fenced under the original activation clocks. This describes an
unresolved source field, not a provider guarantee that the record is preliminary.
Only a later complete authenticated batch earns cash authority. A correction
still needs its complete predecessor contribution; absence of an original
amount cannot be turned into a reversal of zero. Missing amounts
on unqualified adapters, invalid decimals and changed accepted native rows keep
their existing guards. The old known-amount fee-posting wait remains readable
through the common lifecycle, with its original financial meaning.

## Cash corrections are ledger legs

Reuse native previous_id, exact predecessor replay and the qualified complete
replacement semantics. Extend ordinary cash-only corrections to the documented
withholding, capital-gain, cash-in-lieu and other recognized cash-only families.
The narrow existing same-kind/day format keeps its exact representation. Wider
PAPER replacements use a new receipt version. Account, native relationship and
any descriptive quantity must remain coherent; a cash correction cannot infer
an asset transfer. A correction reverses the original contribution under its original cash-flow
classification and settlement day, then applies the replacement under its own
classification and day. Both legs, native references, receipt and cursor commit
atomically. Zero remains explicit. The source cannot revise share quantity via
a cash correction. Replayed, forked, changed, missing or consumed predecessors
refuse. Existing revision receipts remain immutable and verifiable; the new
receipt version retains both contributions rather than erasing an accounting
period or netting external capital into income. Corrections invalidate prior
plan/current reporting evidence through the existing membership commitments.

## Custody is separate from allocation

Reuse the existing native share-receipt store and restricted-security result.
Normalize documented stock/mixed reorganizations and voluntary action postings
into exact per-asset custody changes, including multiple destinations. Capture
only authenticated executed USD native postings with explicit cash, native
asset identity, group identity and exact quantities. Alpaca's ca_id is optional;
when absent, scope the actual provider group_id by its native activity family.
No symbol, elapsed time or invented identifier can substitute for group identity. Cash legs keep their normal
cash-ledger owner. A zero cash leg does not prove that other legs have arrived.

Match posted share changes against the complete current owned-account snapshot
and the pre-event command/fill inventory. Preserve restrictions on every affected
asset; they cannot authorize new purchases or disposal of delivered securities.
A later posting invalidates the current observation and is reconciled afresh.
The receipt explains current custody, not corporate-action finality, entitlement,
strategy holdings or completion of an unknown group. Missing identities, pending
settlement, overlapping orders/actions, ambiguous source ownership or incomplete
quantity equations remain pending/unexplained. Tender, rights and warrant support
observes already posted activity; it never sends an election or exercise request.

An in-kind transfer keeps its independent capital-valuation boundary. A separately reviewed
attributable, version-bound market mark is required before a non-cash capital
receipt can be valued. Activity price, aggregate ACATS value, delayed tax basis and
account NAV are not substitutes. Lack of a qualified mark leaves valuation
explicitly unverified and never creates cash or historical return authority.

## EOD signals are scoped observations

Provide a typed optional source for eod_balances_ready and eod_positions_ready.
Broker API endpoint access and correspondent scope are distinct from the current
Trading PAPER credentials. The operator-supplied qualification digest records
configuration provenance; it does not verify endpoint entitlement or create a
financial capability. An unconfigured source performs no HTTP
request. A configured source must bind its actual origin, operator-selected
provenance digest and account scope; credentials are never sent across origins. Finite requests use
bounded replay and retain original event identity and system date. Delayed,
missing, duplicate and changed events remain explicit.

These signals can explain source preparation progress. They cannot populate a
missing amount, certify an account cash interval, advance the financial activity
cursor or make old performance verified. Account-qualified cash/holdings checks
remain necessary after a signal. No system signal becomes an installation,
activation or trading prerequisite merely because the provider documents it.

The optional system reader is used only for activation diagnostics after a
pending preparation releases its transaction. It uses separate sandbox Broker
API credentials, a fixed HTTPS origin with redirects disabled, a three-second
whole-observation bound and at most 512 messages. It closes after both dated
positive signals, performs no financial cursor write and brackets the account.
The shared SSE decoder bounds each assembled data frame to 256 KiB of text.
An absent scope performs no extra account or system request.

## Qualification

Use credential-free production-shaped input and isolated PostgreSQL tests. Cover
stream interruption after positive data, retry/restart without cursor progress,
missing-to-complete cash fields, unchanged hard deadlines, and permanent corrupt
records. Exercise correction type/day changes, zero replacements, forks,
rollback and restore. Exercise multi-destination and partial custody groups in
both delivery orders with exact fractional quantities, unrelated reductions and
blocked increases. Falsify native identity, account, amount, quantity, scope and
clock guards. Exercise EOD capability absent/denied, late dates, malformed or
changed events and advisory-only behavior. Preserve prior economic source
inventories and exact historical receipts. Run targeted adjacent execution,
activation, dashboard and restore checks, then publish a ready PR and follow CI.


## Provider contracts and release boundary

The source contracts are Alpaca's [Activity SSE](https://docs.alpaca.markets/us/docs/activity-sse),
[regulatory fees](https://docs.alpaca.markets/us/docs/regulatory-fees),
[system events](https://docs.alpaca.markets/us/docs/sse-events#system-events),
and [Broker API system-event endpoint](https://docs.alpaca.markets/us/reference/subscribeToSystemEventV2SSE).
An optional source field is not a guarantee that a particular executed record
will be populated later. EOD endpoint documentation does not qualify the current
Trading PAPER credentials for that separate Broker API source.

This successor retains all 138 original source inventories byte for byte and
adds the exact installed main `61d7b1776949ac86fa89dd49308e27a0dc870ad2`
(542 modules, closure `f2d3ab8c46ce7225dbde685b08061d0f0e99ed72411e3a596f34c067d92efc90`).
The candidate has 545 modules. Historical architecture checks reconstruct exact
original PAPER module bytes through a separately pinned predecessor fixture;
they do not rewrite historical behavior hashes. The new source boundary has its
own complete-map and unknown-neighbor checks. Host wait handling and runtime
wire handling ship together and require the normal host/runtime qualification
before any later installation or activation.
