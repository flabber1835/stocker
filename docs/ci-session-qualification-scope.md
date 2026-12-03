# All-hour CI and current-session recovery evidence

Decision: 2026-10-24, before implementation, following the owner's restoration
of backups, CI and reviewed PAPER releases. `sentinel.complete` is an all-hour
software owner. Its complete tracked collection must execute with zero skips;
neither the owner verifier nor its JUnit acceptance is relaxed.

The whole-worker scenario added during live preparation deliberately uses real
service-loop UTC, host/PostgreSQL skew sampling and database leases. Its original
financial/authority/observation/calendar clocks remain explicitly synthetic.
Its generated source must name the actual current closed-session obligation,
and the real execution wake must still be future so new submissions can be
shown deferred. During an open session that finite pre-open profile is genuinely
unavailable. A calendar-dependent pytest skip therefore does not belong inside
the all-hour `tests/sentinel` owner.

Keep the fourteen pure process-ownership and positive-order-evidence tests in
`tests/sentinel/test_current_service_recovery.py`, with the same removal
falsifiers. Move the composed scenario, preserving its body and real guards, to
the explicit selector in `tools/current_session_service_recovery.py`. It has one
named manual owner, `execution.current-session-worker-recovery`, registered in
`config/current-session-qualification.json`. This is separate operational
qualification, not a silently omitted CI test or another generic authority
framework. The existing CI ownership registry/verifier is unchanged.

A small runner validates that one finite registry and selector, refuses provider
credentials, requires the existing independently owned private PostgreSQL 16
context, and uses actual UTC to assess the real schedule before invoking pytest.
An unavailable session yields BLOCKED, never PASS or a fabricated earlier clock.
Direct invocation of the scenario also refuses if the boundary changes after
preflight. A fresh evidence directory owns the invocation; retained claims,
JUnit and logs are never overwritten. PASS requires exactly one passing scenario
with no skip/failure/error/deselection. Receipts bind the actual module/registry,
JUnit and log bytes and retain scope NONE for authority/native/live permission.

The manual module imports only the explicit source-cache isolation fixture and
its existing canonical generated fixtures. It does not opt into any legacy
schema, backup or clock-skew seam. Runtime, broker, calendar, UNKNOWN, funding,
authority, completeness and command guards are unchanged. There is no request to
the running paper account, backup media, backtest or a native broker.

This separation is not an additional installation/activation gate and does not
require waiting for another market open. The owner may run the finite manual
scenario in an available current session; CI still proves the all-hour software
scope and full PAPER installation uses the existing supported release gates.
Original opening timing is a different sealed campaign and is not proved by
either these pure tests or the whole-worker functional scenario.

Run the status command inside the reviewed private test environment:

```text
python -B tools/current_session_qualification.py status
```

When eligible, with the existing explicit private PG16 URL, physical system ID
and ownership token supplied by the host launcher:

```text
python -B tools/current_session_qualification.py run --evidence-dir NEW_DIRECTORY
```

The exact manual pytest selector is stored in the registry and may also be
invoked by the host's frozen-source private qualification launcher. Its result
retains that launcher's original commit/source/physical-container evidence.
The ordinary CI module tests registry identity, both actual-calendar outcomes,
missing-evidence refusal, and preservation of the manual scenario's scope.

## Explicit remote current-session campaign

Decision before implementation, 2026-12-03 UTC. The existing production
composition workflow may explicitly dispatch `campaign=current-session` for
the same registered manual owner. This adds no automatic PR scenario or release
gate. Preserve the ordinary source-selection, database-preflight and composition
jobs: an additional skipped job would break their exact-success promotion
contract. Select one current-session composition matrix entry only for the
explicit manual dispatch, retaining its exact-head checkout and setup. Ordinary
GO campaigns keep their existing commands and acceptance rules. The manual
dispatch has its own concurrency suffix so it cannot cancel normal qualification.
The manual
campaign publishes separate owner evidence, without ordinary composition
checkout/reuse artifacts, and cannot qualify a PR-triggered promotion source.

Build the existing pinned production image and test lens from that exact SHA.
Use one disposable, labelled container with no network or provider secrets,
one CPU, a two-GiB memory/swap ceiling and 512 PIDs. Immediately before starting
it, require the shared fresh host-memory admission check with its two-GiB bound
plus the existing one-GiB reserve. Mount source read-only and evidence writable.
The existing direct-selector allowance above applies: the exact registered
scenario uses its independently owned private PostgreSQL fixtures inside this
container; no running account or external database is admitted.

Validate the unchanged manual registry and actual current-session eligibility
before launching and again before pytest. An unavailable or crossed execution
wake remains BLOCKED/refused, never a skip or fabricated PASS. Accept exactly
one passing registered scenario with no skips/errors/failures. Bind the scoped
NONE receipt to commit, source/module/registry, image/container, log and JUnit
identities. Retain container exit/OOM and cgroup memory events before deletion.
Always attempt cleanup of only the exact native container ID whose operation
label and image still agree; report refusal or cleanup failure without PASS.
The local 512-MiB exit-137 attempt produced no JUnit and remains failed evidence,
not a qualification result. This explicit campaign does not relax any owner,
private-host, financial, clock, broker or ordinary CI guard.

### Restoring the supported worker fixture

The first explicit campaign at `085e5296e012960117939621db17464d2fdc52ec`
(run `47055212462`) failed one scenario with no skips. Its owned container was
removed; native OOMKilled was false and cgroup oom/oom_kill/max counters were
zero. Worker A invoked the deliberately retired `ProductionAutomation.run()`
API, exited, and the parent waited for a recovery lookup that could never occur.
Retain that failure as qualification-fixture evidence, not a production defect.

Restore the existing documented assembly: construct the recovery-aware
`ProductionAutomation` selected by `automation_worker`, then invoke its actual
service loop with its connect factory, bounded control wake, real UTC, ordinary
async sleep and `alert_wake=None`. Keep the worker's idle-observer teardown.
The original generated market/authority clock remains a synthetic financial
input. The private provider's `/v2/clock` timestamp is sampled fresh from actual
UTC on every read; its is_open/next_open/next_close fields remain explicitly
generated financial/calendar inputs. Recovery's host datetime, SQL clock and
unchanged broker/host/database skew comparison all remain actual. This supplies
the existing guard's external input instead of patching that guard or its
host clock. It proves neither native clock-skew behavior nor exchange
availability. Service, lease, process and monotonic clocks remain actual.
Do not bypass backup,
clock-skew, transport, authority or callback guards. The direct `.run()` remains
forbidden. Parent observation must report an exited owned worker immediately
instead of spending its unchanged observation budget waiting for impossible
progress. Preserve exact PID/start identity, UNKNOWN recovery, lease takeover,
the original future execution wake and one-POST assertions.

### Generated inputs across both authority observer processes

The `051` campaign (`47059672469`) reached the real private provider with whole
workers A and B, then timed out waiting for B's partial-fill recovery after the
provider reconnected. Retain the failure. Its provider trace contains no later
GET and no OOM; the final control/cycle rows were not captured. Source tracing
found that only the callback authority observer received the disposable public
roots and generated financial clock. The supported service's separate spawned
idle observer used default roots and actual financial time. A refusal there can
carry a current subject and block the cycle while its worker remains alive;
that explains the symptoms but is not an observed final database verdict.

Supply the same explicit generated public-root file and the financial clock's
current instant to both real observer entrypoints. Capture the idle observer's
instant when its original constructor is called, after setup advances business
time, using a module-level picklable wrapper. Keep the original observer class,
spawn, shared progress, fences, SQL, leases, host/PostgreSQL/skew clocks and
monotonic budgets intact. Never replace an observer's verdict, disable control
wakes, patch recovery's host datetime, or rehabilitate invalid/expired authority.
Both wrappers must still parse the real supplied roots and execute the original
authority validator. Add negative input/expiry checks and a removed-handoff
falsifier. On failure, retain a bounded read-only snapshot of control, cycle and
instance scheduling fields before the existing private-control cleanup fences
the test database; failure to collect that diagnostic cannot mask the primary
failure. Keep financial books, account/order payloads and secrets out of it.

### Actual certificate lifecycle with generated market time

The follow-up campaign's bounded diagnostic observed an engaged kill switch and
a BLOCKED cycle with `idle signed certificate lifecycle changed`. The issuer
had used the generated pre-open market instant as the certificate's not-before
time. PostgreSQL's actual clock was earlier. The production parent's SQL-only
mutable lifecycle check correctly refused that future certificate; it must not
be patched or bypassed, and existing certificate rows must not be retimestamped.

Mint a new disposable certificate using a freshly sampled actual database time
for issuance, not-before, review, installation and activation. Its explicit expiry
is one day after the later of that actual instant and the generated market
instant, covering weekends/holidays while retaining the production 35-day cap.
The shared test issuer accepts an optional aware expiry; ordinary callers keep
their existing one-day default. Production candidate/claim validation owns the
ordering and maximum lifetime. Before any worker starts, require the actual
SQL-only lifecycle check and genuine signed-certificate verification at both
actual and generated instants. Keep future/not-yet-valid and expired refusals.

Market data, provider economics, calendar and financial callback inputs remain
generated. Full idle authority observation still consumes that declared
synthetic financial time: this campaign does not certify an actual-time parent
idle attestation, native broker timing or opening latency. Host/database skew,
SQL lifecycle, process, lease, callback and monotonic clocks remain actual;
no production guard, permission, expiry limit or deadline changes.

### Crash before publishing the recovered execution wake

The `42b` campaign proved B's positive partial recovery and durable future
`RETRY_WAIT/EXECUTE` wake, then incorrectly expected replacement C to observe
the completed order immediately. Its no-GET wait follows the existing
[recover-the-same-obligation contract](audit-repair-recovery.md): a restart
inherits that recorded wake. Retain the failed expectation, not a production
scheduler defect. Do not move the wake, host clock or recovery guard.

Choose an explicit earlier crash boundary for B only: invoke the original
service `_invoke` once with unchanged arguments, let its canonical RECOVER
callback finish and durably record the partial order, and signal a context-owned
event after its actual READY_TO_EXECUTE result returns. First retain that exact
result as a fresh, fsynced private sibling receipt of at most two MiB. A failed
write must fail the fixture before signalling readiness. The parent reads the
bounded original diagnostic and keeps the protected cohort's reserved-cash
assertion against the actual partial command and unchanged funding basis.
Receipt retention does not alter or forward the callback result. Pause the parent for at
most ten seconds before it can publish that result into the future execution
wake; fail the fixture if it is not killed. The normal callback heartbeat has
already ended. The parent must observe the committed partial order, the still-
due RECOVER/RECONCILING cycle and a live original B lease before killing its
exact owned process. C can then legitimately recover the completed order and
publish the unchanged future execution wake. Keep all final positive order,
cash, funding, UNKNOWN and one-POST assertions.

After C stops and its real lease expires, start ordinary worker D without the
fault option. Require a new higher live lease while the cycle's last fence and
future wake remain C's; no premature adoption or broker request is permitted.
Prove D completed an actual supported loop tick, then stopped cleanly, with
unchanged cycle/fingerprint, command/fill/event journal, source book and provider
request counts. This separately qualifies restart after a committed future
wake instead of expecting the scheduler to ignore it. Default fixture behavior,
callback results, production code, original clocks, permissions and budgets are
unchanged.
