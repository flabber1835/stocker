# Consolidate market-boundary orchestration

Decision before implementation, December 3, 2026. The owner authorized one PR
covering the market-open, market-close, idle and adjacent-path audit. The
independently fetched base is
`94c621d1b8d92252c05759399224aabf98103001`. Development uses a new sparse
feature worktree. Delivery is a ready-for-review PR; merge, installation and
activation are separate operations.

## Authority and equivalence

Preserve the canonical Wealth Core book, controller decisions, input price
domains, command journal and immutable historical evidence. Keep explicit
UNKNOWN outcomes, positive recovery, long-only/unlevered guards, PAPER-only
operating authority and REQUIRED_V1 durability. The protected backtest and
running services are outside this work. No new persistent permission cache,
financial book, runtime role or automatic broker operation is introduced.

Simplification follows existing boundaries: collect evidence under its owner,
classify it with pure typed rules, persist through the existing fenced owner,
and present the classified facts. Existing lock scopes, commits, final source,
account, cash, certificate and transport checks retain their original order.
Compatibility decoding preserves old wire bytes and original clocks. A new
type or smaller function cannot confer authority.

## Adapter dispatch

The REST fill diagnostic currently calls a parent method which dynamically
dispatches back into the financial adapter's SSE override. Give REST and SSE
traversal explicit names. Production adapter behavior should select reviewed
transport and observation helpers directly, without accumulating semantic
overrides through successive hardening classes. Retain the historical ticker
variants as separately uncertified compatibility surfaces: their names must
never become aliases granting the financial adapter's certification. Preserve
public final-adapter identity, exact response validation, native asset addressing,
capability flags, account brackets, pagination and UNKNOWN classification.

## Verification lifecycle

Group the Reader's attempt clocks and lifecycle into typed state with explicit
queue, running, deferred and terminal transitions. Keep retained financial
results, identity-read failures and the uncommitted failed-attempt handoff
independent. Extract pure transition/validation rules from worker I/O and
presentation. Preserve the original queue/work/total/supersession budgets,
clock-regression checks, one physical child slot, coherent result/diagnostic
capture and commit-before-ack ordering. Retry never rebinds an old attempt's
identity or gives its deadline a fresh lifetime.

## Operational classification

Complete the shared closing-work classification using the existing readiness
handoff, callback ownership and quiet-notification contracts. Typed progress
variants distinguish admission, candidate attestation, verifier rollover and
deferred verification. Shared consumers derive reason, exact subject/owner,
observation time and the minimum original deadline from the same facts.
Financial readiness, present stops, historical incidents and display progress
remain separate. Keep known negative evidence visible and unmeasured verdicts
unavailable. Legacy message adapters remain closed; new producers use typed
reason codes. Missing, foreign, expired or malformed evidence refuses normally.

## Execution orchestration

Decompose long orchestration functions at evidence, policy, action and result
boundaries. Resolve runtime composition explicitly and share pure disposition
rules across execute/recover without merging their operation grants. Extract
stages with typed records, preserving existing callback supervision and every
fresh broker boundary. Historical fixture/admin choices remain explicit.
Preparation cannot submit; recovery cannot establish a new plan or revive old
economics. Durable adoption, reductions, settlement, fresh sizing and increases
retain their existing sequence and cash barriers.

## Coherent read evidence

Extend the existing facts/native-subject/display-basis parameters into one
typed frame owned by a read-only repeatable-read transaction. Reuse schema,
catalog and subject setup only in that same transaction. The frame binds its
connection and transaction and refuses use after commit, rollback, another
connection or isolation change. Independent observations and final publication
fences remain fresh. No connection-wide/global successful verdict is added.
Retained SHADOW inventory must still detect changed or added dependencies;
history length alone does not justify replacing it with a revision number.

## Bounded account and notification work

Evaluate the at-most-16 valuation append edges in one SQL operation, preserving
the complete physical versions, exact counter delta, allowed-field comparison,
positive finite equity, aware clocks and all original refusal behavior. Compare
the new implementation against the current per-edge oracle on private PG16.

Build client-key quantity coverage and fill-key receipt indexes once per native
notification observation. Scope receipt reads where supported, retaining exact
economic/provenance comparison and immutable conflict handling. Keep the
publication-time reread after network I/O. PAPER fill collection reuses a client
only within its unchanged finite observation; per-GET authority checks remain.
Make collector due-time priority explicit and retain a single bounded job.
Account and fill deadlines and issuer opening deferral remain unchanged.

## Close acquisition

Hoist unchanged selection/action digests out of the monthly acquisition loop.
Hash an already canonical reference payload once and preserve independent price
fingerprints. Reduce repeated session-navigation metadata reads where an exact
bounded session inventory preserves duplicate/key/order detection, all rows,
and the final unchanged binding check. Keep bounded per-session traversal and
its C collation. Admission, normalization and independent expected-key sealing
retain their separate checks. The complete 300-session acquisition and provider
corroboration remain required; no assumed new-day-only refresh is introduced.

## Timing and subprocess mechanics

Share finite clock-budget and session-boundary primitives where their semantics
are identical. Keep separate purchase, reduction, final HTTP, watchdog, verifier
and display policies. Equality at an exclusive upper bound stays expired.
Shared subprocess/channel/reaping mechanics must preserve parent death,
packet limits, cancellation, no replacement before reap and role-specific
fork/spawn choices. Do not combine credentials or grant scopes through reuse.

## Source history and qualification

Keep all authenticated historical source closures and economic witnesses. Use
the existing registry/generator for the complete candidate and new predecessor
edge. Reuse decoded immutable source material only after exact byte/hash
authentication within its owned operation. Unknown edits, missing/extra
members and tampered history still refuse. Do not repin economic goldens or
reinterpret an old semantic witness against a later endpoint.

Qualify each stage with focused regressions and executed guard-removal
falsifiers. Compare command identities, financial/disposition outputs, event
ordering and refusal codes to retained baselines. Record operation counts and
bounded before/after measurements; do not claim end-to-end speedups from small
mechanism probes. Preserve real PostgreSQL rollback, clock crossings, original
negative outcomes and shutdown behavior. Add a broker-simulated composed
close/idle/open/close scenario using production entry points, alongside the
existing long idle soak. Cover early close, source correction, subject changes,
publisher/backup contention, partial fills, UNKNOWN, kill/takeover, worker death,
negative proof, display/ACK handoff and restart.

Additional containers require fresh whole-host memory admission and finite
resource limits. No production volume/network/credentials enter qualification.
Required exact-head CI must pass. Document any performance proposal rejected
by measurements with its evidence; do not weaken a guard to obtain a speedup.

## Implementation and evidence ledger

The following workstreams are tracked together in this PR. Completion evidence
and exact test commands will be recorded here after implementation.

| Workstream | Status |
| --- | --- |
| Explicit REST/SSE dispatch and adapter consolidation | Pending |
| Typed verifier lifecycle | Pending |
| Shared progress/status classification | Pending |
| Execution orchestration stages | Pending |
| Transaction-owned read evidence | Pending |
| Batched account append proof | Pending |
| Notification indexes, observation client and job priority | Pending |
| Close acquisition digests and navigation | Pending |
| Timing and subprocess primitives | Pending |
| Retained source history and composed qualification | Pending |
