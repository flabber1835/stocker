# Autonomous trading continuity repairs

Decision: 2026-11-28, before implementation. This change starts from
`1b4bcbfc7587927b7dd8a098315a65802dd7691e` and repairs the current
source's avoidable daily-continuation, acquisition, automation-entry and alert
delivery stalls. It grants no LIVE authority or new financial policy. The
canonical Wealth Core book, controller, PAPER account binding, journal,
UNKNOWN outcomes, long-only/unlevered guards, backups and original execution
cutoffs remain authoritative.

## Identity and price dependencies

The current-window continuation must distinguish a retained security identity
from an economic input that requires a current-publication price bridge. A
`security_cooldowns` key alone preserves Wealth Core's no-reentry memory and
ages through canonical daily transitions. It does not require a new snapshot
bar, a prior-close signal anchor, a retained price history, or signal-basis
reconciliation. If the same security is held, pending, reserved, selected by
the controller, or retained in a price-dependent terminal/mark memory, that
stronger role retains its existing complete price and action guards. No price
is synthesized, no holding is written off, and no book state is reset.
New current-window states explicitly protect selected-only feed anchors through
restart. Their return base is `median5.selected_closes`; `last_known` remains
an economic mark for Wealth Core roles and need not retain a selected-only ID.
Historical state serialization and checkpoint hashes keep their prior format.

### Retained checkpoint compatibility (2026-11-28 activation follow-up)

The installed release remained fenced when financial GO replayed a committed
current-window checkpoint: its signed feature input carried four cooldown-only
history keys from the prior compiler, while the new reader expected only price
dependencies. A read-only replay with the prior dependency rule then reached a
second mismatch: the state serializer still required cooldown-only feed anchors
that the new kernel deliberately omitted. No financial GO or PAPER authority is
granted by this diagnosis.

Current-window feature inputs now have two explicit wire semantics. Existing
`sentinel.current-window-features/1` inputs retain the prior compiler's exact
cooldown-inclusive dependency set. Newly compiled inputs use
`sentinel.current-window-features/2` and require exactly the price-dependent
set plus the controller's selected witnesses. The feature schema participates
in the existing signed feature hash. A legacy input may be replayed only
through the already authenticated historical checkpoint path; new publishers
emit version 2. A state that has advanced under version 2 must reject a
version 1 input.

The state envelope retains its existing version and exact encoding for old
states. An optional, fixed `feed_dependency_policy` field is absent from every
legacy state and is present only after a version 2 current-window transition.
When absent, feed and mark retention use the original cooldown-inclusive
path-dependent set, preserving historical state and checkpoint hashes. When
present, feed retention requires price-dependent identities plus selected
witnesses; economic marks require only price-dependent identities. A
cooldown-only identity remains in Wealth Core's canonical no-reentry memory
without a feed price anchor. The policy field is validated on every restart and
cannot be attached to another strategy. Neither the broker nor controller
selects this policy.

Qualification must replay a pinned predecessor-generated version 1 checkpoint
to its exact old hash, then advance and restart a version 2 state with a
cooldown-only identity and no price anchor. Mislabelled or incomplete feature
dependencies, missing held or selected anchors, malformed state policy, and a
version 2 to version 1 downgrade must refuse. The corrected release requires
new protected CI, signed publication, and a fresh financial GO before its
separately supervised PAPER activation; the existing refusal remains retained.

Qualification must advance an exited security's cooldown after it leaves the
active provider inventory, including a restart from committed state. Held,
pending and selected-witness missing prices must still refuse. The cooldown
continues to prevent reentry until its canonical session count expires.

## Selected-witness late price completion

The daily transition must identify the narrow case in which a retained Median-5
selected security still resolves to itself in the next publication, has no
terminal or conversion value, and lacks its current-session bar. This is a
typed pending source condition, not a failed strategy or a synthetic zero
return. The preceding signed daily checkpoint and its exact immutable shadow
observation authenticate that the security was selected and bind the prior
state hash. The execution layer and broker state supply no part of that proof.

Alpaca source admission must retain an active ordinary asset's existing
contiguous tail when the sole missing close is the current session. This
continuity-only tail remains subject to raw/adjusted pairing, corporate-action
quarantine, adjustment, split-predecessor and dividend guards. Its reference
identity and observed historical bars enter the immutable snapshot, but it is
excluded from the admitted-population floor and has no current candidate
signal or invented close. The compatible reference interval extends through
the source target as an expected listing interval; coverage records the absent
bar. This generic market-data rule uses no strategy or broker state. A later
valid current bar changes that symbol from continuity-only to admitted without
changing its reference identity or prior canonical bars. The source records
the true admitted count separately from its reference-row count.

Before the original next-open cutoff, the supervised rolling service may make
one fresh same-session source acquisition for that exact pending identity. The
existing source job and publication remain immutable. An unchanged observation
leaves the pending state intact. A newly observed bar may enter through a
separate price-completion supersession edge only when the publisher, under its
exclusive corpus lock, verifies the signed checkpoint, exact shadow state,
selected identity, prior publication, strategy, session, and pre-open timing.
The source's merger-only same-session action-pending gate permits this
request-bound price acquisition with unchanged action terms; the publisher
still requires exact action and identity equality before admitting the bar.
The checkpoint binds the prior-day publication. The publisher traverses the
authenticated correction chain from today's predecessor back to that
prior-day publication; it does not equate the checkpoint with today's candidate.
The safety budget is eight same-session correction edges after the original
publication. The prior-day hop is separate from those eight edges. The publisher
authenticates the existing chain and refuses a prospective ninth edge before
inserting a receipt, so it cannot create a tip that readers must reject. The
publisher also refuses a same-session replacement without a reviewed merger,
selected-price or cursor-bound recovery correction path before inserting a
receipt. Ordinary same-session verification remains read-only. Every admitted
same-session successor therefore carries an authenticated supersession edge.
Readers reject a no-edge publication whose predecessor has the same session,
including any pre-fix orphan; it cannot serve as a chain root for a later
correction.
The dated reconstruction selector may inspect the original publication plus all
eight corrections. An exhausted budget remains a typed pending condition and
does not authorize an unverified replacement or an expired trade.
The predecessor must lack that identity's current-session bar and the successor
must add it with valid positive prices. The successor may add other
current-session bars but cannot remove or alter any prior canonical bar, add an
older-session bar, change benchmark/reference content, source identity or
action facts, or change provider/normalization policy. The admitted-count rise
must equal the number of new current-session bars; all other non-component
source facts stay equal. Every non-target source component keeps the same
component name, canonical content SHA and row count; fresh acquisition proof
timestamps may differ. Only the target-month SEP canonical content may change.
The edge binds both
snapshot IDs, the selected identity, prior state hash, checkpoint evidence and
the exact added-bar-key digest. Every reader authenticates the complete edge
chain, including after evidence retirement; the merger correction remains a
distinct path with its own rules.

Only a checkpoint-authenticated selected-witness pending intent can use this
edge. A direct same-session publication request, a missing held mark, a changed
bar, a new action, a consumed predecessor, a different strategy, and a late
attempt all refuse. If reobservation or publication does not produce the exact
bar, the original pending condition remains and no financial state changes.
The publisher verifies the full shadow record and fresh target-month SEP
component only when creating the edge. Subsequent reads authenticate that
one-time proof through the signed receipt, request, publication chain and any
surviving source bytes; they do not stream the historical shadow state on every
read. This remains valid after the daily checkpoint advances or source payloads
are lawfully retired.
The next admitted source window may recover the decision under its existing
dated-source contract; this path does not extend the original trading cutoff.
The price-completion edge is prospective for snapshots created with the
continuity-only source policy. A pre-upgrade same-session snapshot that omitted
the identity and its historical bars cannot be retroactively rewritten through
this edge. After the original open, the existing
`CURRENT_INFORMATION_RECOVERY_V1` dated-source contract may reobserve the
unconsumed session when the signed prior state proves a selected-only witness
has no current bar or terminal value. The reconstruction request binds that
witness and prior state hash. Before publishing, it reauthenticates the
checkpoint and immutable shadow record and requires the new source candidate
to supply a positive same-identity current bar or valid source-bound conversion
terminal. An unchanged source refuses without adding an empty recovery
publication; a later service wake can reacquire. This applies to both a
pre-upgrade omitted-reference snapshot and a prospective snapshot whose bar
arrived only after the original cutoff. The recovery publication states current
information and grants no backdated trading authority. The old snapshot stays
immutable and no manual economic value is supplied. Qualification must show
restart, repeated absence, eventual bar or conversion, and canonical state
commit without replaying a financial command.
For an omitted-reference predecessor, the current-information source may add
the identity row and its previously absent historical bars along with the
newly observed target close. Every old canonical bar and existing reference or
action row remains byte-equivalent; additions require newly admitted target
identities and the same canonical source component content outside the target
SEP period, except a refreshed OpenFIGI TICKERS component may change its
observation-day payload when the normalized selection, identity bindings and
existing reference rows remain equal. SFP benchmark content and ordinary
ACTIONS content stay equal. The one-time canonical material compilation still validates the
retained prior state and any conversion terminal before publication.
The old/new canonical bar comparison streams in session/security order so
publication admission does not retain two full 300-session books in memory.
For a newly source-bound conversion, recovery may instead add exactly one
effective-session merger term for the selected old identity. Existing terms,
provider identity bindings, benchmarks, and every nonconverted canonical bar
remain unchanged. The converted old identity may leave the new reference and
its old bars may leave the rebuilt candidate because the source now quarantines
the acquiree from ordinary price admission; the signed prior-day snapshot and
canonical merger bridge retain its economic anchor. Only ACTIONS and SEP
component content may change for this conversion; inventory and benchmark
content remain equal. The canonical material compiler must produce a complete
source-bound terminal with a positive successor close before publication.
For a same-symbol merger, one provisional current-session identity break may
disappear only when the added conversion matches its ticker, old/new provider
IDs, prior snapshot and session, and first affected target session exactly.
All unrelated identity breaks and binding facts stay equal.
If the predecessor already has an authenticated effective-session conversion
but its successor close is absent, an unchanged conversion may instead gain
the positive successor target bar under the ordinary price-addition rules.
The selected old ID need not receive a close in either conversion case; the
canonical material compiler must produce its complete terminal.
If the source frontier has advanced past the stalled session, the same bounded
reconstruction request may append a marked current-information publication for
that older target. Recovery selects the unique newest authenticated marked
publication for that unconsumed target even if a later source publication became
current after a lost reply. It checks the cursor, selected strategy, prior state
hash, signed publication receipt and input binding; it does not reinterpret an
older dated publication as current data.
The later sessions then advance one by one under their own reconstruction
proofs. Neither ordering grants an expired session's execution window.
Marked after-open recovery selection inspects the unique newest marked
publication for the unconsumed target across strategies. Before using it, the
reader refuses if any newer publication for that same target lacks the mark;
the separately permitted later source frontier has a different target. It
then authenticates the selected publication's signed
receipt, any same-session correction edge, snapshot binding, exact input
marker, cursor and prior-state binding. A malformed newest candidate refuses;
selection does not fall back to an older publication. If the authenticated
newest job belongs to the exact retained prior strategy, that strategy differs
from the newly admitted strategy, and the existing economic migration rule
proves compatibility, the old publication remains signed history but carries
no authority for the new decision. Selection raises a distinct stale-strategy
dependency. The acquisition step catches only that dependency and reacquires
current information under the admitted strategy; it must not fall through to
an older dated publication for the same target. A direct state-commit read
still refuses until the fresh current-information publication exists. Any
other strategy mismatch refuses.
The default input reader still requires the selected strategy. Marked recovery
count is not a same-session correction depth: the earlier eight-candidate scan
did not authenticate older marked candidates before returning the newest.
There is no count ceiling on the newest-marked selection and newer-target
refusal.
This recovery is bounded by stable canonical selected source identity. If the
provider's active asset universe changes before a late t bar can be acquired,
the present Alpaca acquisition path may no longer reconstruct the same t
selection; it must remain pending. Arbitrary-delay convergence across that
inventory drift needs a separately qualified retained-target-universe source
mode and is outside this repair. No stale or inferred bar is substituted.
Qualification falsifies unchanged and malformed reobservations, changed old
bars, references, actions, policy, post-open timing, consumption, a lost reply,
and restart. It proves the late valid bar can complete the same canonical daily
transition without changing Wealth Core's return rules.

## Bounded provider cooldown

An HTTP `Retry-After` from Alpaca or OpenFIGI is provider metadata, not
authority to suspend future autonomous source acquisition indefinitely. A
credible hint up to one hour remains a lower bound. A larger valid hint is
bounded to one hour for that provider; the next request rechecks the provider
and a renewed 429 may establish another bounded cooldown. The effective
bounded delay is the one persisted and returned to the current job scheduler.
Neither the job deadline nor the source publication checks are extended.

The durable source cache is disposable acquisition state. On reading an
existing pre-upgrade cooldown farther than one hour ahead, atomically reduce
its expiry to no later than one hour from the read. This prevents a prior
oversized hint from stranding the upgraded publisher. Provider keys remain
separate. Invalid, negative, nonfinite and overflowing values must not create
a long or unhandled pause. Qualification covers numeric and HTTP-date hints,
both providers, restart, an old oversized cache row, and renewed 429s.

## One production automation runner

Only the supervised `automation_supervisor` and its `automation_worker` run
the unattended financial loop. That worker keeps the recovery-aware service,
backup and clock checks, fixed source mode, fenced lease, and separate alert
dispatcher. The historical authorized `automation-run` CLI route remains
recognizable but refuses before constructing a runtime or touching a broker,
outbox or financial state. Its error directs the operator to the supervised
service. This removes the second composition that can acquire a lease with
different retry rules and consume alerts through a no-network log adapter.

The inherited `ProductionAutomation.run()` API also refuses before opening a
database connection or entering `AutomationService.run()`. It is not an
alternate production launcher, including when called on the recovery-aware
subclass. The supervisor-owned worker continues to invoke its recovery-aware
service loop directly with `alert_wake=None`; callback and idle-authority
observers may still construct the composition for their bounded checks, but
do not run the financial loop. The separate alert dispatcher alone delivers
committed outbox rows through Web Push or the configured HTTPS webhook.
The financial composition no longer accepts or defaults an alert transport
adapter and no longer owns notification-history repair. Its legacy
`dispatch_alert()` and `alert_wake()` methods explicitly refuse before a
claim. This keeps previously committed rows in the outbox for the independent
dispatcher even if an integrator calls an old method directly.

Qualification proves the CLI refusal is broker- and outbox-inert, and that the
direct `.run()` and legacy alert-hook refusals are connection- and outbox-inert,
while the installed
worker still selects the recovery-aware service. An active live leader's
existing lease protection remains in force.

## Committed alerts survive health-observation failure

The alert dispatcher owns delivery of already committed outbox rows
independently of the automation-health projection. After a successful database
connection and dispatcher registration, a health-read failure is reported with
its original cause and leaves health status unavailable. The dispatcher rolls
back that read and may still claim and deliver due outbox rows on a usable
connection. It must not publish a healthy projection from the failed read.
Database connection or rollback failure retains the existing bounded retry and
independent webhook diagnostic path. A later successful health read resumes
normal projection without erasing the preceding incident.

Qualification includes a pending critical alert with malformed control history
and a usable outbox, followed by a repaired health read. Web Push delivery must
not be silently replaced by logging; database-unavailable behavior remains
separate.

## Readiness receipt work

The readiness and status readers may use an unauthenticated existence probe
only to choose their legacy no-publication fallback. A present publication is
always authenticated, including its receipt chain and rolling binding, under
the actual publication pin before producing a verdict. A nested preview reuses
its existing owned pin. The material reader retains its independent validation
boundary after other reads. No receipt verdict is cached across transactions,
connections or versions. Qualification compares legacy and rolling results and
proves a damaged receipt still refuses under the pin.

## Exact source handover

The new market-data, checkpoint, automation and reader code changes the
complete executable source identity. Add an exact successor to the existing
URL-selected retained-source transition profile, rooted in the independently
verified `1b4bcbfc7587927b7dd8a098315a65802dd7691e` main tree. Preserve
every earlier source map, certified fixture, historical seal and refusal rule.
The successor pins each changed or added executable source byte and grants no
financial authority, LIVE mode, account substitution or backtest rewrite.
Unknown source bytes still refuse. The backed PAPER release must qualify this
successor with its own runtime identity and required CI before installation;
an old certificate or installed image is not relabelled as new evidence.

The publication repair also changes the conservative economic input compiler
`sentinel.feed.operational_snapshot`: its exact successor SHA256 is
`53a5b07adf8d78976469134d5df83831661ed5d8d11fdc178a6580ab3c072c77`.
The older close-lineage and sealed-read predecessor reconstructions remain
valid only for their original exact sources. Admit this successor separately,
with its actual compiler digest in the economic identity, rather than mapping
it onto the earlier retired-edge contribution. Its new
`sentinel.feed.price_completion` dependency is a source admission and recovery
guard, not a separate book or execution authority; pin its exact SHA256
`b5ae0d83885d6181df37bb4c70552fd2ddb4bf3484e22bfe1a722b7a8f0ff4eb`
and classify the edge as `SOURCE_GUARD`. The URL-selected complete-source
profile pins both files as runtime source. The economic manifest reader
authenticates the additional edge and port before computing the new strategy
identity. Preserve the v2 manifest's historical compiler contributions and
predecessor source witnesses; renew only the reader self-hash and manifest
envelope needed for the reviewed successor. A changed compiler byte, helper
source, port byte or dependency cannot inherit the predecessor's economic
identity. No historical PAPER certification is transferred to the successor.

The exact `sentinel.core.window_continuity` successor SHA256
`7db94da806f7c194eb9bfd46a05b6458d505f3b81f65e2868a678dba5119bbb5`
adds a declared edge to the existing economic contributor
`sentinel.core.session` for the identity-versus-price dependency test. Admit
that one edge only for those bytes; the successor contributes its actual digest
and the historical dependency map stays unchanged.

The source-basis qualification must distinguish the new session and compact
window compiler bytes from their historical performance and daily-session
witnesses. Reconstruct each historical witness by reversing only the reviewed
changes from the independently verified main source, checking the complete
resulting byte digest before applying the older transition. The current
identity-versus-price compiler bytes contribute their actual digests; a changed
neighbor cannot inherit a prior performance or compact-window contribution.
The daily-session facade already contributes its actual source digest when its
paired decoder is this successor. A decoder-only mutation changes the decoder
and aggregate identities while the unchanged facade digest stays equal.
The same complete daily-session mapping includes rolling-store storage: the
successor decoder withdraws the historical paired storage contribution, so
the current reviewed storage contribution remains distinct. Reconstructing
the exact main compiler restores the historical paired storage contribution;
the rolling-store source file itself does not change for this decision.
