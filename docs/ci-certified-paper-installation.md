# Installation without financial admission

Decision: 2026-10-07. [Installation/activation separation](installation-activation-separation.md)
supersedes the financial ZIP and prospective-window prerequisites for software
installation described below. Protected software certification is verified
independently. A financial ZIP, source preparation, offline signer and actual
trading session are exclusively activation requirements. Existing financial
validators remain strict and never promote a NO_GO into paper authority.

Use `bash scripts/sentinel-autonomous-deploy.sh` to install dormant, fenced
software. To install and separately queue the supported dual activation, use
`bash scripts/sentinel-autonomous-deploy.sh --mode dual --activate-when-ready`.
An optional `--validation-bundle ZIP --confirm-reviewed-go SHA256` binds only the
activation request; absence of that ZIP does not block installation. The
coordinator otherwise runs the canonical locked GO producer after installation.

# Installing the CI-certified single runtime

## Qualified PR image promotion

Decision: 2026-10-10. Successful PR qualification is reusable after merge when
the **complete Git tree** of the actual merged commit equals the tested PR
tree. This includes workflows, tests, locks, build files and production code.
The protected main safety workflow selects one merged, same-repository PR and
one successful exact-head safety run/attempt, with successful applicable PR
checks, composition and browser runs. Composition also supplies a retained
proof of its actual checkout tree, including synthetic-merge execution.
Missing/expired evidence or a changed tree selects full main qualification.
Malformed, ambiguous or tampered evidence and unavailable authority are refusals.

The PR retains its checksummed tested runtime and version-2 certification input
for 90 days, matching publication evidence retention. Harness checkout proofs
use the same retention. Main verifies the original downloaded ZIP against its
GitHub artifact digest before extracting its exact bounded member inventory;
the internal checksums are checked independently. Main loads that exact image
ID. A metadata-only Docker build changes only the
OCI source revision label and `SENTINEL_IMAGE_SOURCE_REVISION` environment
entry to the actual merged SHA. All filesystem layer digests, OS/architecture,
entrypoint, user, commands and other configuration must remain identical.
This is neither a production rebuild nor a new execution of the PR suites.
A credential-free, network-disabled runtime identity probe verifies the new
commit environment. Tests of promotion itself execute in the PR.

Version-3 certification embeds the original version-2 input, merged PR identity,
original successful run/attempt identities, artifact ID/digest and both image
configuration/layer records. Counts, test inventory, locks, capability and
adversarial/mutation evidence must exactly match that original input. The main
qualification run retains its own identity separately from original execution.
The existing protected workflow-run publisher re-observes the GitHub authority
and loaded image before signing and registry publication. The independent host
verifier checks both main publication and original PR authority; versions 1/2
remain supported. Reuse never turns a skipped or failed original test into PASS.

Composition and browser main runs use the same eligibility decision and retain
a reuse receipt rather than rebuilding/repeating their PR suites. Full main
fallback still runs those suites. Backup/internal harnesses already run before
merge and have no main-push trigger. Applicable optional checks must also pass.
No elapsed-time, trading-session, broker, book or installation admission rule is
changed. Software certification remains separate from financial activation.

### Runner generation for image transfer

Decision: 2026-11-17. Pin the safety image builder, its parallel consumers and
exact-head assembler, and the protected publisher that loads the certified
runtime to the explicit `ubuntu-24.04` runner label. GitHub's
[`ubuntu-latest` migration](https://github.com/actions/runner-images/issues/14748)
can assign different OS generations to jobs in one workflow run. In PR 601,
the build and successful worker used Ubuntu 24.04 image `20261111.370.1`,
while the final exact-head assembler used Ubuntu 26.04 image
`20261111.196.1`. The downloaded bundle's archive hash and both image-config
digests matched the builder's manifest, and a 24.04 worker loaded that same
bundle with the expected IDs. The 26.04 assembler loaded both named images,
but at least one loaded image ID differed; the old generic diagnostic did not
identify which. Certification correctly refused.

Keep the archive hash, exact source/attempt, image revision and both post-load
image-ID comparisons mandatory. A runner migration requires an independently
qualified change of this explicit label across every image producer and
consumer; it cannot be handled by accepting a different loaded ID. On refusal,
name which image reference diverged and report only the expected and observed
image digests, so a runner compatibility failure can be diagnosed without
weakening the certificate.

### Host PostgreSQL qualification generation

Decision: 2026-11-17. Pin the Alpaca simulation, internal-state, production
composition and backup reliability workflows to `ubuntu-24.04`, and require
the CI host PostgreSQL toolchain to be major version 16 before creating any
fixture database. These campaigns use the host server, unlike the safety
image's separate test lens.
Backup reliability also has one digest-pinned PostgreSQL 16 container test;
that does not cover its other host database fixtures and physical scripts.
The current supported PAPER schema and its exact migration-ledger constraint
fingerprint are qualified against PostgreSQL 16; a different server major must
not be accepted by loosening that fingerprint.

In PR 601, the preceding successful run used Ubuntu 24.04 with PostgreSQL
16.15 in the Alpaca, internal-state and composition campaigns; backup also
passed on Ubuntu 24.04. During GitHub's `ubuntu-latest` rollout, the next run
used Ubuntu 26.04 with PostgreSQL 18.6 in the first three campaigns; backup
ran on Ubuntu 26.04 and inherited its host database. Composition, internal-state
and backup fixtures then refused the ledger constraint fingerprint at setup;
backup also refused the exact recovery-marker fingerprint. Alpaca's
mutation campaign also had a failed unmodified baseline under PostgreSQL 18,
so a reported surviving mutant was not evidence that the execution guard had
changed. Keep that baseline gate strict. The host setup helper now refuses a
non-16 toolchain explicitly, before any fixture starts or a mutation result is
reported. A future PostgreSQL major upgrade requires separately reviewed
schema compatibility and qualification; the CI label alone cannot grant it.

### Protected publication retries

GitHub can retain several provenance artifacts under one name when protected
publication is retried. If discovery finds that name more than once on a
retried run, resolve the exact successful attempt through GitHub's attempt-jobs
endpoint. Require one matching successful publisher job and its successful
evidence upload step. Require exactly one artifact created during that step's
reported interval. An ambiguous candidate within the interval or incomplete
attempt metadata refuses. Every selected artifact still undergoes the existing
workflow binding, archive hash, manifest, exact attempt and attestation checks.
Keep evidence from failed attempts available for review.

## Partial CI reruns and qualification provenance

Decision: 2026-12-02. PR promotion evaluates the PR qualification checks for the
tested head, including applicable optional PR checks. A separately dispatched
manual campaign is not PR qualification. GitHub returns both events' check runs
for one commit, including duplicate job names; mixing them can make a fully
qualified release impossible to promote.

Exclude a check only when its positive check-suite identity belongs to an
independently listed `workflow_dispatch` run for the exact same repository and
tested head, and the check itself has the expected GitHub Actions app and head.
Require the manual-run identities to be unique and disjoint from the five
selected PR producer runs. Malformed or unavailable authority refuses. All other
checks keep the existing uniqueness, required-name and completed-success gates;
the selected original PR workflows, jobs, artifacts and same-tree proofs remain
independently verified. This does not reinterpret failed, cancelled or incomplete
manual campaigns as successful qualification, delete their evidence, or permit
their runtime artifacts to replace the successful PR producer.
Verify the selected producer runs first and reuse those returned identities when
checking that no manual suite overlaps a producer suite; do not fetch each run
again just to classify its checks.

Qualification: 208 focused promotion, certification-manifest, host-verifier and
host-compatibility cases passed in the network-disabled Python 3.12 test image.
The original policy failed the mixed-event regression. Executed omission
falsifiers detected both removal of manual-suite filtering and removal of its
exact-head guard. Python 3.8 grammar checks passed. A GET-only replay against the
actual retained PR663 producer authority accepted the qualified PR while keeping
the failed/cancelled manual records unchanged; it issued no certificate and made
no runtime or financial mutation. Required CI still owns release certification.

Decision: 2026-10-16. A workflow's latest validation attempt is distinct from
the attempt that produced retained qualification. GitHub can report an inherited
job under a later attempt after rerunning only a reporting job; neither that
attempt number nor artifact timestamps identify the original test execution.

New PR safety runs retain a small, digest-verified producer proof after uploading
the tested runtime. It binds the runtime artifact ID/digest, exact source/tree,
original run/attempt and canonical certification-input digest. Promotion plan
version 2 records both the latest validation attempt and the evidence-producing
attempt for each workflow. Browser/composition producers retain their existing
attempt-bound checkout proofs. A completed, successful latest workflow and all
current applicable checks remain mandatory. The original evidence-producing
jobs must also pass; only the two safety synthetic-tree reporting jobs may be
superseded by successful current reporting. The original exact-head carrier,
runtime build and every test/replay worker must succeed. No failed test, skipped
worker, cancelled execution or incomplete exact-head carrier becomes reusable.

Selection, promotion, publication and the independent host verifier preserve
and re-observe these identities. Original certification counts, image ID, locks,
manifest and input digest remain unchanged. They never adopt the latest attempt
number merely to satisfy certification. Missing provenance on a rerun selects
full qualification before image promotion; malformed, mismatched or ambiguous
proofs refuse. Version-1 plans keep their original strict same-attempt behavior.
Normal merges reuse qualified PR evidence without repeating the suites. No
production trading, activation, backup or runtime policy changes.

## Certification input identity

The host verifier uses the same strict UTF-8 JSON object reader for the artifact
documents, GitHub responses and decoded DSSE statement. Scalar/list/null roots,
duplicate fields and non-finite JSON numbers (including overflowing numeric
literals) are typed certification refusals.
Workflow run and attempt identities are positive JSON integers; booleans,
strings and fractional numbers cannot become an identity through `int()`
coercion. Repository and artifact workflow identity fields retain their exact
integer types as well as their values. This tightens validation of the existing
schemas and does not issue signatures, change trusted publishers, grant broker
authority or create a trading-hours prerequisite for installation.
The refusal helper is a terminal typed raise. Exception handlers retain that
refusal and its original Python exception context; there is no second
`AssertionError` path after a helper that cannot return.

Image-build, image-promotion and dependency-closure host records apply the same
strict input policy. Docker inspection is JSON with exactly one image, an object
configuration and labels, a canonical image SHA256, a canonical source commit,
and a list of canonical repository digests. False, null, arrays or incomplete
digest strings cannot become an empty configuration or a frozen image identity.
Both explicit non-finite constants and overflowing JSON numbers are refusals.
Loading a retained build rechecks distinct runtime/test image identities.
Loading a promotion binds each role back to the original frozen build identity
as well as its commit; the runtime and test repository digests remain distinct.
Malformed path values receive the same typed refusal as other malformed fields.
These checks validate existing record schemas and grant no deployment authority.

The read-only runtime selector applies this strict JSON policy to Docker and
Compose replies as well. Duplicate fields, non-finite numbers and a numeric
revision label cannot produce a misleading `MATCH` or selected-image report.
Docker source and image identities remain strings with their canonical formats.
This preflight remains observational: an unavailable image is reported for the
certified lifecycle to acquire, and generic promotion remains disabled. It does
not issue a certificate, select a trading session or enable financial work.
The supported selector writer retains ownership of its temporary descriptor
until stream creation succeeds. Permission or stream-creation failures close
that descriptor, remove the temporary file and preserve the previous selector.
This cleanup does not weaken atomic replacement or enable generic promotion.

## Installation work and recovery milestones

[Readiness workflow](readiness-workflow.md) supersedes the fresh physical copy
and full restore on every activation below. An exact current-image selected-base
proof can be reused with a newly committed, authenticated archive checkpoint.
Absent/ineligible proof still requires the ordinary full milestone once.

Decision: 2026-10-07. Installation first checks the selected startup/issuer
contract in the exact promoted runtime, before financial transitions. Candidate,
offline issuer and runtime share the required feature-session count; formed
current-window evidence uses 299 features, 126 formation transitions and one
decision. Equivalent decimal cash spellings have one formation-plan identity.
Dual observation evidence uses the reviewed shadow starting cash, never current
broker equity. Broker equity remains an execution sizing/affordability input.

Candidate CLI commands can select an issuance-relative not-before delay. The
CLI captures one UTC-second lifecycle reference before work and uses that same
reference for both issued-at and not-before. Installer default delay is zero;
explicit future delays and all signed activation boundaries remain enforced.

An unchanged installed behavioral AND feed schema needs no migration, backup
status, fresh pre-migration base or replay during software installation. Financial
backup readiness belongs to the separate preparation/activation phase, as defined
in [installation separation](installation-activation-separation.md). A schema
mismatch retains the fresh exact pre-migration base and physical
replay before explicit migration. Connection/transport errors are refusals, not
evidence that a migration is needed. Newly formed/authorized state gets one fresh
base and full semantic restore while paper remains killed, before kill release.
Decision: 2026-10-15. A physical-only pre-migration replay must also support
a pristine application database. It still verifies the immutable base bytes,
original cluster/WAL identity, exact committed marker, target LSN and paused
recovery state. Requiring application tables before their initial migration
deadlocks a cold install, so that table-presence check belongs to the full
semantic restore path. Physical-only completion never writes a full semantic
receipt or permits paper activation. Newly formed state still requires the exact
runtime's full semantic restore before trading can be enabled.

Final receipt persistence reuses that milestone instead of making another copy.
Maintenance sees installer ownership as a normal standby state, not a failed
backup; WAL archiving continues. Exact-base, metadata, cluster, target marker and
runtime restore receipts remain mandatory before bounded retention.

Persist reviewed mode under the writer fence before starting panel/sender once.
Authorized CLI dependencies are initialized and checked once per installation;
new certificate files receive a fresh permission pass. Every command still
performs its own runtime/schema and signed-authority checks. Candidate stdout
remains strict JSON; safe diagnostic stderr streams to the visible installer
terminal during formation. Human progress distinguishes enrollment permission,
paper transport readiness and unproven paper-account return accounting.

## CI setup and recovery campaign budgets

Decision: 2026-10-06. The database preflight job has a 20-minute whole-job
budget, including PostgreSQL/package installation and cleanup. Backup reliability
has 30 minutes for its sequential fault, physical recovery, promotion and runtime
media campaigns. The previous 10/15-minute limits cancelled PR481 even though the
database tests passed and backup scenarios were still progressing. These remain
bounded job deadlines; all existing assertions, scenario ownership checks and
required-check aggregation remain mandatory.

Decision: 2026-10-06. The complete source-seed warmup lane has a 60-minute
whole-job budget, including checkout, image download/loading, all 20 tests and
evidence upload. Its passing PR run needed 37m41s for tests and almost 44 minutes
overall. The merged run spent 13m11s fetching the repository and exhausted the
previous 45-minute limit after 19 tests passed. The additional setup margin does
not remove tests, reduce the million-row fixture, or change production deadlines.
Rolling lanes retain their 60-minute budget; all other matrix lanes retain 45
minutes. Exact-source, same-attempt evidence and failure aggregation are unchanged.

Decision: 2026-10-14 UTC. The ordinary general shards also receive a bounded
60-minute whole-job budget. PR521's general-2 shard passed all 1,538 tests in
44m24s, but its 45-minute job deadline included checkout and image loading and
cancelled the step before the successful lane could be sealed. Reserve the same
setup, cleanup and evidence margin as the rolling and warmup lanes. Keep each
complete deterministic shard, all test/coverage requirements, exact source and
workflow-attempt bindings, and refusal of missing or cancelled dependencies.
All remaining matrix lanes keep their existing 45-minute limit. This changes
only CI scheduling; production, source, backup and execution deadlines are
unchanged. Do not reuse an unsealed cancelled lane as successful evidence.

Decision: 2026-10-14 UTC. Refresh rolling-shard cost estimates using PR521's
protected run 38517231659. The runtime module consumed approximately 27 minutes,
paper-input checks 18 minutes, and retained-runtime activation was still running
when their shared lane reached 60 minutes. The other three complete rolling
lanes finished their tests in 22 to 25 minutes. Give retained-runtime activation
a conservative 40-minute estimate until a complete run supplies its duration;
weight all observed multi-minute modules rather than assigning them one minute.
Rebalance the existing four deterministic, disjoint, complete module shards.
Keep the 60-minute job bound, source/attempt-bound evidence and every test.
Do not interpret the cancelled lane as passed or retry it without its matching
workflow-attempt image bundle.

## Read-only operational shadow preflight

The installer must inspect the Alpaca/OpenFIGI lineage under the same closed-
session preparation policy as the deployed shadow worker. Its credential-free
CLI reader must not inherit the offline historical path's following-open cutoff.
The read-only `--preflight --operational-inputs` command explicitly selects
operational input validation and preparation timing. It still verifies the
rolling provider receipt, source/configuration bindings and retained lineage
inside a read-only transaction, then rolls back and closes the connection.
The additional option is valid only with preflight; it cannot select a worker,
health loop, ingestion or financial advance. No provider or broker credentials
are needed or forwarded. Actual workers retain their existing credential and
source gates. `NOT_STARTED` proves only safe preparation, never a prospective
decision, signed paper authority or permission to place an order.

Every installer adapter, including the post-wait causal-publication binding,
must forward the reader's explicit environment unchanged. That environment
removes broker/provider credentials and supplies the exact reviewed runtime,
observation enablement and review hashes. An explicit empty environment must
remain empty; only an omitted environment may use the installer's environment.
The causal adapter retains its existing absolute wait/open deadline and exact
disposable-container ownership. Qualify this adapter through the real reader
CLI, including refusal, timeout cleanup and unchanged shared configuration.

[Paper installation qualification](paper-installation-qualification.md) records
the real GO result, installation failures, corrections, local test boundaries,
and the remaining actual paper deployment evidence.

## Structured CLI output and hot administrative schema gates

Decision: 2026-10-07. CLI diagnostics, including HTTP client logs, go to
stderr. Stdout remains the command's structured result so the installer can
parse one complete JSON document. Keep the strict JSON parser; do not discard
unexpected prefixes or infer successful inspection from an exit code alone.

Administrative certificate, account binding/adoption, rollout and automation
commands validate the established behavioral schema through
`require_runtime_schema`. They do not run `CREATE`/`ALTER` against hot tables.
The installer's explicit backed-up migration remains the sole installation
step that upgrades the schema. Missing or incompatible schema still refuses
before authority changes or broker construction. This also prevents repeated
schema DDL from deadlocking against the already-running panel/sender readers.

The earliest broker identity preflight uses execution's canonical account
identity: account number when supplied, otherwise UUID. A configured UUID alias
for an account with a number is an explicit configuration refusal before
enrollment. It is not a different account, but cannot be signed as the runtime
subject. Never silently rewrite an existing binding or certificate. A supported
configuration correction requires proof of the same account and fresh GO.

Qualify real HTTP-client logging with strict installer parsing, all affected
CLI gates with a migration tripwire, and actual PostgreSQL runtime validation
while a health reader holds the same table locks that exposed the deployment
failure. Local qualification grants no deployment or broker authority.

## Operator services are installation dependencies

Decision: 2026-10-05. Every installation mode starts the private panel and waits
for its database/schema readiness. If Web Push or the legacy alert webhook is
configured, start the independent dispatcher using the same pinned runtime and
wait for its health before releasing automation. Recheck both services before
writing a successful installation receipt. Financial activation separately
rechecks operator services after its required backup/restore milestone.
An unavailable configured sender is an installation failure, not an optional
omission. A deliberately unconfigured transport remains explicitly unavailable.
Do not start broker automation to obtain notification delivery, stop the sender
when financial activation fails, or grant the panel broker credentials.

Docker readiness alone does not supervise a stopped container. The durable
dispatcher heartbeat and the panel's operational verdict remain the independent
observations of absence, including while trading is disabled. Test submission
reports sender availability and a durable receipt; the browser checks that
receipt for push-service acceptance rather than claiming delivery from enqueue.
Transport acceptance cannot prove that iOS displayed a notification.

## Independent failure cleanup

Decision: 2026-10-04. After a deployment transition fails, first attempt the
durable emergency fence, then independently attempt to stop automation and
shadow. Failure to stop either service must not suppress the other stop attempt.
Report each unavailable cleanup boundary and preserve the original deployment
failure. Do not describe best-effort cleanup as confirmed fencing when the
database or Docker operation failed. Qualify the actual public installer class
with emergency-fence failure and each service-stop failure.

## Administrative identity on weekends and holidays

Decision: 2026-10-04. Installing a paper account must not depend on the wall
clock falling on a trading date. Administrative inspection and empty-account
binding use the XNYS session at or before the current New York calendar date
for their symbol-identity resolver. On a trading date this remains that date,
including before the open; on a weekend or exchange holiday it is the preceding
session. The broker account is still observed at the actual current time.

Keep the rolling reader's existing identity bound: a request beyond the
published close may use only the immediately following exchange session.
Do not extend stale publications, change time, infer a future listing, relax
signatures, or alter order scheduling to make installation pass. Ordinary
execution and recovery continue using their explicit plan/cycle sessions.
Apply the same administrative policy to inherited-account inspection,
empty-account inspection, and empty-account binding. Qualify all three CLI
owners with the real exchange calendar and real PostgreSQL rolling resolver,
including weekends, holidays, New York date boundaries, and refusal when the
publication is genuinely too old. Installation at any time does not permit
trading outside the execution contract's session window.

## Deployment backups and recurring maintenance

### Composed recovery deadlines

Decision: 2026-10-10. A physical producer's 600-second copy/verification
worker must fit inside its host command, including preflight, the worker's
30-second termination grace, marker/WAL publication and receipt output. The
installation and recurring-maintenance owners therefore allow 900 seconds for
the complete base command. The in-container copy budget remains 600 seconds.
The former equal inner/outer budgets could kill a verified copy before it was
published; partial copy progress was also lost when timeout output dropped
stderr. A timeout retains both bounded diagnostic streams and refuses success.

Installation recovery uses one 3,600-second monotonic deadline after acquiring
the existing exclusive target lock. Base, chain verification (600 seconds) and
full restore (2,100 seconds) each receive at most their phase cap and the
remaining invocation time. A later phase never renews the deadline. The ordinary
maintenance owner keeps its existing 3,600-second outer bound and uses the same
base-command cap. Exhaustion cannot publish an installation recovery receipt,
release the kill switch, authorize retention or leave a host child running.

The isolated restore PostgreSQL worker remains alive for at most 2,160 seconds,
plus its existing 30-second kill grace. This covers the host restore's
2,100-second bound and cleanup, including the existing 600-second semantic
validator. The previous 1,800-second worker lifetime could expire while semantic
validation was still inside the host's valid budget. Worker expiry is a fallback
for a lost host; successful drills still stop their disposable resources.
No data, identity, media-lock, exact-base, full-semantic-proof or broker guard is
relaxed. Qualify slow successful children, whole-deadline exhaustion, partial
stdout/stderr, late descendant writes, both restore modes and recurring renewal.

Decision: 2026-10-04. Pre-migration and final deployment base backups wait for
the existing canonical target lock for at most 3,660 seconds. This covers the
maintenance invocation's 3,600-second outer deadline and 60 seconds for process
cleanup and lock handoff. The wait covers the entire tick, not just its
2,100-second restore subprocess. Recurring
maintenance may hold that lock while it verifies a physical restore; normal
contention must not abort an otherwise valid installation. The installer
requests this wait explicitly. Ordinary backup and maintenance commands retain
their immediate contention refusal. Waiting neither terminates the owner nor
accepts its result as the installer's required fresh backup.

Use nonblocking flock attempts and one monotonic deadline, then verify exclusive
descriptor ownership before starting the child. Invalid wait requests, timeout,
target/ownership failure and backup failures remain refusals. Waiting cannot
renew or replace the deadline, change an inherited lock, or run two producers.
Qualify actual process contention, timeout, argument validation, inheritance,
and both installer backup phases.

## Qualification scope for the operational provider replacement

The 2026-10-04 local campaign also covers the Alpaca/OpenFIGI replacement.
Review and exercise the source transport, typed security classification,
classification age and restart reuse, raw/split price pairing, corporate
actions, normalized snapshot publication, formation and daily continuation.
Use real captured data for the cold acquisition and appliance run, and isolated
PostgreSQL tests with explicit provider/clock fixtures for deterministically
reproducing unavailable or malformed responses and next-session behavior.
A fixture result must not be described as a real-provider daily deployment.

Exercise the actual shadow worker entrypoint through publication, durable
formation, source failure, retry, next-session commit, and repeat/restart.
Assert that legacy Sharadar acquisition cannot be reached and no broker plan,
command or fill is created. Qualify the adjacent GO renewal/deadline, installer
fence/recovery, automation source-check and leader/retry paths separately.
The broker-capable deployment phase remains separate: simulator evidence and
shadow success do not establish actual paper account execution or unattended
trading. Record incomplete qualification explicitly before publication.

## Semantic restore after book formation

Decision: 2026-10-04. An empty or still-forming database does not exercise
rolling-origin verification. A formed rolling book requires its reviewed source,
configuration and initial-publication bindings as well as the actual runtime
commit and immutable image digest. The isolated semantic restore launcher must
forward exactly those five non-secret deployment facts, alongside the receipt
key and isolated restore database connection. It must not forward the primary
database URL, provider credentials, signing key, execution authorization or a
whole host environment. The validator still compares the retained checkpoint
with the actual source/runtime and configuration; absent or changed facts must
refuse, never fall back to trusting the restored payload alone.

Qualify the actual launcher argument/environment boundary and falsify a missing
or changed binding. A successful pre-formation restore is not evidence for a
formed book: exercise a complete physical restore and semantic validation after
the real book has earned its attestation, using the exact immutable runtime.

## Bounded shadow health after full formation

Decision: 2026-10-04. The real full-universe appliance earned a prospective
SHADOW_GO/VERIFIED decision but its five-second container health probes could
not finish repeated retained-book authentication. Killing a probe parent also
left its dependency child readers behind. Health must not reproduce the book.

After the canonical worker fully verifies a rolling decision, it may publish a
small, authenticated health projection bound to that exact runtime/config,
database identity, authority record, and fresh PostgreSQL row versions of the
retained behavioral and publication inventory. The projection is health-only:
GO, strategy status, execution admission and broker guards retain full financial
verification and never consume it. Probes reread the cheap inventory and causal
session boundary; missing, malformed, stale or changed projections cannot report
an attested healthy book. A fresh database without a retained origin continues
through the existing reconstruction/liveness checks. A worker projection write
failure cannot change or acknowledge a financial result.

Decision: 2026-10-10. The behavioral row-version inventory for this broker-free
shadow hint includes only the canonical shadow-owned namespaces: `shadow-`,
`rolling-`, `catchup`, `formation-` and `runtime-admission:`. Publication history
remains included. PAPER sizing, reconciliation, broker cash and execution
receipts share the storage table but belong to execution; their normal writes
must not invalidate a verified shadow's health. Unknown or changed rows within
a shadow namespace still invalidate the hint. This scopes a liveness hint to
its owner; it does not remove any financial verifier's dependency checks.

Use an atomic bounded file and publication-receipt HMAC. Do not cache verdicts
across row-version/config/database changes or claim that a health projection is
financial authority. Qualify tampering, changed rows/publication/config, causal
lag, restart, projection I/O failure and a large retained origin without decoding
its payload in the probe. Linux dependency observer children must install a
parent-death SIGKILL before opening dependencies, with a parent identity race
check; killing a Docker probe parent cannot leave readers running indefinitely.
Use Docker's init process for the long-running shadow, automation and alert
supervisors so dead orphan observers are reaped. Do not add a supervisor-wide
waitpid(-1) handler: it could consume a financial worker outcome owned by Popen.
Test parent death and orphan reaping through the actual container configuration.
Preserve the formed book and incident evidence,
then repeat exact-image local GO and persistent shadow qualification before PR.

## Cold dual installation and the canonical writer lock

Decision: 2026-10-04. Cold formation and administrative/execution certificate
installation acquire the same exclusive Sentinel writer lock. Complete strict
empty-account enrollment and observation authority installation while all
publishers remain quiesced and automation remains disabled and killed. Then
start the broker-free shadow, wait for its exact signed decision-close
attestation, and prepare and reconcile the paper plan before releasing paper
automation. Installing authority is not trading activation. Never solve this
startup race by removing the lock or retrying an unknown certificate mutation.
An enrollment/authority failure cannot start shadow or release automation.

The subsequent plan/control writes require the explicit
[activation writer handoff](installation-activation-separation.md#activation-writer-handoff).
Quiesce the attested publisher before those writes. Keep automation stopped
through release, then prove the resumed shadow and exact plan before starting
the dispatcher; an immutable attestation alone does not establish an idle writer.
## Heartbeat observation availability during formation

Decision: 2026-10-04. The real appliance repeated a one-second filesystem
heartbeat observation timeout while the canonical formation worker remained
alive. A supervisor heartbeat is a liveness projection, not the durable
acknowledgement of the financial worker. An unavailable heartbeat write must
leave health stale and retry its bounded observation without abandoning a
supervised worker or guessing its outcome. Coalesce the warning until recovery.
The original monotonic worker deadline continues through observation failures;
only an observed worker result or observed supervised signal termination can
acknowledge its durable pending attempt. A terminal worker refusal still latches
with heartbeat storage unavailable. Arming, active-worker proof and durable
acknowledgement failures retain their existing fences. Startup with an
unacknowledged pending attempt remains refused. No broker authority changes.
Qualify transient recovery, persistent filesystem stalls, deadline termination,
terminal refusal and restart with actual child processes. Compare automation's
existing bounded observation-loss deadline behavior and execution recovery too.
## Local shadow qualification before publication

Decision: 2026-10-04. Qualify deployment changes locally before opening the
fix PR. Use a clean feature branch and its exact single runtime image, real
Alpaca/OpenFIGI inputs, the ordinary durable backup producer and runtime
guards, canonical book formation, post-commit shadow verification, and restart
verification. Broker trading remains disabled and killed. Preserve the prior
database and incident markers before a fresh diagnostic installation; never
discard historical research data or import simulated decisions as proof.

This is explicitly unpublished operational qualification, not CI certification
or signed deployment admission. It must not issue account-binding/execution
certificates, enable paper automation, modify the production certificate gates,
or claim that a local PASS is a certified deployment. Exercise backup renewal
while formation is active and preserve actual failures, fixes, image/commit
identity, checkpoint progress and the boundaries left untested. Continue local
fixes and targeted regressions until the complete shadow path passes; then
publish one validated PR. Broker enrollment and activation follow separately
after the resulting release is certified.

The local cold qualification preserves the previous failed appliance database
under a distinct retained name before creating an empty `sentinel` database.
It uses the ordinary Compose project, selected immutable local image ID and
backup scripts, avoiding project-name or certificate bypasses. Existing keys,
research archives and backup generations remain untouched. The old backup timer
is paused during this explicit transition, then recurring maintenance uses the
same clean checkout and image as the diagnostic shadow. Local reviewed facts
are bound to a diagnostic report marked `LOCAL_ONLY`, never a forged GO ZIP.
The existing certified installation remains reproducible from its clean checkout;
the diagnostic installation cannot be admitted to paper execution.

## Archive metadata during backup renewal

Decision: 2026-10-04. PostgreSQL's `pg_stat_archiver.last_archived_wal`
reports the latest successfully archived object, which can be a backup-history
or timeline-history file rather than a WAL segment. A canonical PostgreSQL
metadata name is a temporary restore-frontier observation: refuse financial
mutation with the existing retryable backup-unavailable type until an actual
WAL segment is reported. It grants no restore-chain or mutation authority and
must not be parsed as a segment, truncated into a segment name, or silently
replaced by an older successful proof. Existing recurring backup maintenance
publishes its recovery marker and advances archival normally.

Malformed object names, invalid timeline/segment geometry, missing selection,
checksum contradictions, symlinks and hardlinks retain their existing integrity
refusals. Valid WAL segments still require the complete bounded, cluster-bound
restore-chain proof. Qualify this distinction at the runtime guard, common
writer boundaries, shadow worker and automation dependency classifier, including
recovery and negative falsifiers. Backup files and their checksums are preserved.

The host status checkpoint uses the same host-Python-compatible name classifier.
For valid history metadata it rereads the complete archive observation for at
most 30 one-second waits. A segment proceeds through the existing full proof;
expiry returns `WAL_ARCHIVE_FRONTIER_PENDING`, without creating another base
or treating metadata as corruption. Invalid metadata still fails immediately.

## Fresh archiver observations inside transactions

Decision: 2026-10-04. Real PostgreSQL 16 qualification reproduced cached
`pg_stat_archiver` values in a held transaction after another connection saw
archival advance. Durability checks and the stale-target probe must discard
that backend's statistics snapshot before each archiver read. Use
`pg_stat_clear_snapshot()`, not a statistics reset, transaction commit, rollback,
or isolation change. This prevents a cached success from hiding a newer failure
and a stale frontier from contradicting a newly selected base. Filesystem and
business publication proofs retain their existing pinning and complete checks.
Qualify concurrent advancement and failure as well as the real PostgreSQL cache
behavior. This is durability observation only; strategy and broker rules do not
change.

## Reviewed command environments and active shadow workers

Decision: 2026-10-04. The real certified cold installation exposed two adapter
failures after GO passed. Every reviewed read-only subprocess must receive its
own exact environment, including the selected image, reviewed shadow bindings
and removal of broker credentials. The installer runner forwards that environment
and the caller's unchecked-result contract without mutating its shared environment.
The preflight and the post-fence recheck use the same adapter.

The durable shadow pending marker means an outcome has not been acknowledged.
It remains mandatory before spawn, and any retained pending marker at supervisor
startup still prevents a new worker. During a live attempt it is not a critical
latch. An ephemeral process proof links the pending attempt nonce to the exact
supervisor and its child, using Linux boot identity, PID, process start ticks and
parent identity. A fresh heartbeat and an unexpired worker deadline are also
required. A critical latch always wins; absent, malformed, abandoned or stale
proof never turns an unacknowledged outcome green. The proof cannot acknowledge
work, remove a durable guard or authorize trading.

Container health admits a proven active worker while it forms or reconstructs
the book; structural refusals remain red. Financial readiness remains a separate
gate: the installer must wait for the exact verified decision-close attestation
before issuing execution authority, and automation retains its existing admission
checks. Without a proven active worker, reconstruction remains unhealthy. Worker
outcomes, bounded semantic retries, signal termination and restart fencing retain
their existing contracts. No strategy, broker state or economic logic changes.

Decision: 2026-10-03. This completes the existing single-runtime contract from
`sentinel-handoff/ci-certified-runtime/PR-C.md` and `PR-D.md` at the reviewed
paper installer. A successful real GO exposed legacy installer checks that
required a distinct candidate image and attempted another image publication.

Normal GO records the same immutable local image ID for its candidate and
runtime roles. Reviewed installation accepts that alias, inspects the image
once, and still requires the exact clean main commit, OCI revision, runtime
source identity, reviewed publication, current account and all admission gates.
The existing explicit local-full path may retain a distinct test lens layered
on the exact runtime; its prefix-layer verification remains mandatory.
Auxiliary image aliases and duplicate inspection records remain refusals.

The reviewed preparation record may include the producer's last 512 sanitized
progress events. The installer validates them with the same bounded progress
parser used by GO. They remain diagnostics; they cannot replace a preparation
PASS, a source proof or any admission gate. Unknown fields and malformed events
remain refusals.

The single-runtime path independently verifies the signed GitHub certification
for current main before entering deployment. It rechecks certification when
selecting the image, binds the registry digest to the reviewed local image ID,
and reuses that immutable registry reference. It never builds, reruns the full
software suite, pushes a replacement image, or treats a local JSON PASS as CI
certification. The legacy test-digest certificate field names the same runtime
digest for this path.

Offline issuer tools are taken from the same verified clean checkout and mounted
read-only at `/app/tools` into this runtime for the issuer invocation only.
Signing retains `--network none`, the existing read-only private-key mount and
the private authority-output mount. The offline tool runs as the host installer
UID/GID so it can read the private key and write private attempt directories
without granting other users access. No second deployable image or persistent
tooling service is introduced. Provider and broker credentials are absent from
the signer. The production runtime modules continue to come from the certified
image, not a source-directory overlay.

This repairs installer conformance; it changes no strategy, account binding,
trust root, signed-certificate requirement, broker endpoint, backup requirement,
fencing or reconciliation rule. A local parser/installer regression test grants
no authority to activate unmerged code. Production activation still waits for
the fixed release's normal merge certification and a matching GO bundle.

## Plain-language casino dashboard

Decision: 2026-10-04, requested by the operator. Present the current simulated
strategy portfolio separately from the Alpaca paper account. Reviewed shadow
mode must use the same independently verified shadow reader as dual mode, but
omit paper reconciliation rather than reading obsolete trial certificates. A
missing, unreadable or stale shadow remains explicitly unverified; presentation
never changes a verdict or uses the health projection as financial authority.

Keep stable internal row keys and raw financial values. A pure presentation
layer supplies familiar labels, descriptions of what each fact means and an
explicit warning when it is not current. Retain original technical values,
reasons and timestamps in expandable details. Explain simulated book formation,
market data and paper account differences on the page, including shadow-only
operation and intentionally disabled paper trading. Notification removal means
disabling that device's subscription, not deleting a received message.

Use a dark casino lounge with gold marquee lights, decorative slot reels,
moving chips and original vector hostess silhouettes. Decorations are
noninteractive, hidden from accessibility APIs and independent of financial
numbers. Animate only CSS transforms/opacity, stop animations for reduced-motion
preferences and keep contrasting status text, legible mobile cards and touch
targets. Serve all art locally. No new trade controls, provider calls, execution
authority or external asset dependency. Qualify both mode selection and truthful
failure/staleness presentation, then inspect the actual desktop and phone views.

The document generation time is sampled after the bounded status reads finish,
not before a potentially slow financial verification. This prevents an old
render timestamp from making every delivered page immediately expire and
reload. Individual fact timestamps and causal validity boundaries are retained
unchanged and evaluated against completion time, so slow reads cannot make an
old healthy fact current. Explicit test clocks remain deterministic.

The read-only semantic restore uses a dedicated 16 MiB temporary directory at
`/tmp/sentinel-restore` and sets `TMPDIR` to that path. Mounting tmpfs over all of
`/tmp` hides the image's baked `/tmp/req/requirements.lock` and changes its
computational identity. Keep that immutable build metadata visible; never
compensate by ignoring the dependency-lock hash or weakening runtime comparison.
The database password, like the receipt key, is forwarded by environment name
and never included in Docker command arguments.

## Installation timing and a fenced source-final wait

Decision: 2026-10-05. A cold installation must not require the operator to
start more than 4h52m30s before the next open. That fixed reserve belongs to the
GO database processing benchmark. It is not an elapsed installation deadline.
The installer may bind an independently verified source-final publication while
its actual following XNYS open is still future. Recheck actual time after
parity and publication verification, before paper-plan preparation and immediately
before releasing the kill switch. Losing that window fences activation; never
backdate evidence, replay a missed open or extend the execution window.

Before the source-final boundary or after a missed open, keep installation
staged with automation disabled and killed. Start and verify the private panel
and configured notification dispatcher before this wait. After binding,
repeat idempotent operator-service startup to load the newly persisted review
configuration. Financial publishers remain quiesced until publication and
account authority are bound.

When a new source-final session becomes eligible, refresh a behind rolling
publication through the same canonical Alpaca/OpenFIGI acquisition and durable
backup guards, with no broker mutations and no Sharadar fallback. Reuse retained
provider parts and permit one successful refresh per target; polling current
ready data does not reacquire it. Then re-earn exact parity, readiness, image,
source/config, account and lineage checks before binding. The original reviewed
bundle remains unchanged, and the later binding receipt identifies the new
publication. A changed target during refresh or binding returns to the same
bounded wait; corruption and non-temporal failures refuse. One monotonic wait
budget covers the entire attempt, including retries, publication probes and
backup renewal. Acquisition waits on recorded temporary provider delays within
that original budget. All disposable source and binding containers have exact
ownership and are removed on completion, timeout or interruption; a killed Docker
client must not leave an unowned acquisition child running.

Installation may stage at any time; active paper operation still requires an
actual prospective attested decision and all existing execution/reconciliation
gates. A slow formation that misses its open fails closed and preserves its
state for explicit recovery. No local test or staged receipt is trading authority.
Qualify the former 4h52 boundary, actual-open equality, post-close/source-final
lag, weekends/holidays, target changes, zero repeated acquisition on polling,
wait-budget exhaustion, loss of fencing and expiry before kill release.

[Activation software proof reuse](activation-software-proof-reuse.md) consolidates
repeat signed-artifact downloads inside one exact activation owner and preserves
independent financial, image, source and final readiness boundaries.
