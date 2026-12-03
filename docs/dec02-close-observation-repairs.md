# December 2 remaining close observations

Decision before implementation, 2026-12-02 Pacific. Base is independently fetched
main `ce075e38845c15c9233798bb3977dea996ebad37`. These repairs follow the separate
opening/recovery-clock repair. Qualify and deliver through a PR; measurements and
private tests do not install a release. Preserve the canonical book, journal,
UNKNOWN outcomes, original proof and callback budgets, REQUIRED_V1 durability,
long-only/unlevered guards and PAPER-only authority. The backtest is protected.

## Account publication and source invalidation

The close's account publisher was blocked by the shadow backend on the guarded
PAPER operational revision row. Non-PAPER cursor changes and shared dependency
changes acquire that same row in their source transaction. A long canonical
transaction therefore serializes independent account appends long before its
financial state becomes visible. Increasing the account's ten-second budget or
weakening invalidation is not a repair.

Move only shared-source invalidation to transaction completion using exact
deferred constraint triggers. Keep the guarded revision rows, invalidation for
every changed source row, physical transaction binding and the account append
trigger unchanged. A commit
must publish source changes and their counter changes atomically. Rollback must
publish neither. Account-only changes remain independent of SHADOW. Truncation
retains explicit immediate invalidation. Unknown namespaces still invalidate
both scopes. Preserve exactly-one-append display witnesses: another committed
mutation must still break their +1 proof. Operational subjects never grant
financial execution authority; an uncommitted source transaction is not a new
published input for another reader.

Install this as a separately qualified operational extension under the existing
quiescent migration/writer fence. Preserve the original signed installation and
its base DDL contract. Authenticate the complete original catalog before replacing
the specifically named triggers. The optional extension's exact catalog must
authenticate every replacement before a reader can project those replacements
back to the original base catalog. Missing, partial, disabled, foreign or altered
objects refuse; generic catalog normalization is forbidden. Carry existing
authenticated evidence coverage only through the exact owned DDL epoch advance;
never repair an already stale or unknown prefix. No ordinary read performs DDL.

Keep the existing restricted dashboard reader's catalog-only boundary. It may
compare exact public trigger/function definitions without SELECT on financial
cursor rows or EXECUTE on pg_control_system. When either privilege is absent,
the base catalog projection compares the complete pinned replacement catalog;
it does not read installation state or grant installation/financial authority.
Privileged installation and runtime verification still authenticate the signed
marker and database binding. Missing, partial, disabled or altered replacement
objects refuse in both paths. Structural cache qualification counts the requested
component independently of its nested replacement comparison.
The cached structural identity must include the new extension's exact native
trigger and function versions, including source tables it does not own. A real
DROP TRIGGER can leave the ordinary DDL epoch unchanged; the prior cache surface
contained only original trigger names and missed the replacements. Include the
replacement surface in the same original finite cache lifetime, without caching
financial installation validity or extending any proof clock.

The native corpus pin still excludes simultaneous publication while its canonical
reader owns the immutable input. A bounded retry behind that owner is expected;
neither a second publisher nor a duplicate canonical book is a repair. The
account collector's unrelated revision lock and the lost display explanation
are the defects addressed here.

## Deferred verification is bounded work, not a negative data verdict

At 21:16:42.674859Z the current SHADOW attempt changed from RUNNING to the typed
DEFERRED/FOREGROUND_BUSY scheduling outcome. Its original total deadline was
21:25:17.775273Z, with no latched financial failure. The readiness handoff admits
QUEUED/RUNNING work but drops this continuation, causing the sampled red feed
interval until the real readiness record arrived. The yield must not create
another full scan or a fresh work/queue allowance.

Admit only a signed current-runtime, current-subject DEFERRED attempt with the
closed FOREGROUND_BUSY/DiscretionaryScanDeferred diagnostic, no completion or
latched failure, coherent original clocks, a fresh active canonical worker, and
the authenticated current operational publication/job/session. Bound the display
explanation by all existing owner, worker, attempt, supersession, publication and
exchange deadlines. It says verification is pending; it never claims READY,
current holdings, a positive financial receipt or execution eligibility. Carry
the same rules through capture, signed publication, HTTP delivery and the
already-ready close's checking headline. Negative results, other diagnostics,
foreign subjects, expired budgets and missing worker/publication proof refuse.

## Pure acknowledgement must not withdraw unchanged source facts

At 23:06:21Z the retained snapshot had no changed financial subjects and remained
unexpired until 23:06:32Z. The review head had advanced by one authenticated ACK.
The existing ACK adapter accepts only an empty acknowledged-alert list, so the
legitimate acknowledgement of delivered alerts withdrew the same current view.

Accept the supported ACK of this exact view with a bounded, sorted, unique list
of alert IDs as well as an empty list. Require the authenticated state and event,
same scope/view, exactly one head advance, reviewed head equality, no active
conditions/warnings/incidents, and no newly unacknowledged critical notification.
Preserve the snapshot bytes, source subjects, generation and original expiry.
This does not create another ACK or a token, renew proof, clear an unseen event,
or allow a changed/expired financial view to appear current. Exercise both sides
of a concurrent ACK with real PostgreSQL snapshots.

## Health renewal must retain its producer and source identity

At 21:17:52Z the old signed health projection correctly refused the changed
inventory. A new inventory cannot inherit its previous financial attestation.
The operational process/renewal indication must instead be tied to one live
canonical producer and its original finite attempt. Any pending renewal handling
must authenticate the exact committed source transition and config, preserve
the old signed hint as historical evidence, and recheck the same owner before
returning. Missing, corrupt, failed, replaced, stopped or expired evidence keeps
the refusal. Financial health and activation still require the renewed actual
attestation. Do not merely catch the exception or relabel every running process.

The canonical producer may publish a separate signed renewal descriptor after
its durable candidate commit and before the expensive current-input attestation.
Bind it to the old signed projection, exact new row inventory/configuration,
target session and already existing signed worker attempt/process identity. Its
deadline is the original worker deadline, additionally capped to a short fixed
handoff window; a heartbeat, read or repeated publish cannot move it. Docker's
operational health reader may recognize that exact pending transition with a
before/after live-owner check. The ordinary financial health reader must still
raise until the real verified projection is published. Further inventory,
configuration or owner changes make the renewal descriptor unusable. A malformed
old projection or unrelated financial failure never earns this wait.
Signed heartbeats may tighten their wall-clock representation of the same
original monotonic worker deadline. Clamp the wait to that earlier bound and
permit a same-owner tightening across observation; any extension still refuses.
When resuming an authenticated, already durable candidate that lacks authority,
finish its validation read transaction before invoking the commit handoff. Keep
the session writer lock and immutable publication pin across that boundary.
Never replay the candidate; retain the subsequent fresh closure, timing, input
and backup checks before the actual authority commit.
An auxiliary SQL failure caught inside the writer scope must roll back its
failed metadata-read transaction before canonical work or lock release proceeds.
Both handoff callbacks occur after durable commits (including the retained
candidate's read boundary); final hint publication follows durable authority.
Those rollbacks cannot discard financial work. The unchanged-hint refresh keeps
its existing context-manager rollback and writer-release contract.
The actual hint can replace and retire the pending descriptor between a probe's
inventory observation and its handoff read. Carry the authenticated inventory
of the hint that refused. Only a newly signed hint with a different inventory
permits one complete re-observation of process markers and real financial health
inside the existing probe budget. An unchanged hint does not trigger a retry;
an unstable successor cannot loop. Critical/unacknowledged markers still win,
and neither this read nor the retry renews any deadline or pending proof.
After the fully verified canonical producer publishes the real replacement hint,
it retires the pending descriptor. A corrupt auxiliary descriptor cannot then
poison every later close. Neither a reader nor an unverified retry may remove or
replace it to restart the handoff clock.

## Whole-host memory pressure

Windows recorded a minimum of 540 MiB available, whereas Linux later reported
about 5.2 GiB available, including about 4.5 GiB of buffers/file cache. Windows
also has material kernel-pool residency. Linux available memory alone is not
whole-host headroom. These observations do not prove that Sentinel owns all
host pressure or that every timeout had a memory cause.

Separate anonymous/process memory, file cache, kernel pools, swap and pressure in
qualification and operating evidence. Any reclamation must be restricted to
positively identified Sentinel-owned resources, bounded and revalidated at the
mutation boundary. Never drop global caches, restart/resize WSL, change unrelated
apps, relax database durability or interfere with the backtest. Report remaining
host pressure honestly when it cannot be relieved within that ownership scope.

Local delivery's additional disposable containers must observe Linux headroom
and, under WSL, Windows physical headroom immediately before admission. Require
one GiB remaining reserve plus the requested container memory ceiling on each
host. Missing/malformed/timed-out Windows counters refuse additional work rather
than substituting guest availability. Record Linux and Windows separately,
including Windows kernel pools. This check never stops an existing application,
changes its ceiling, writes a trading failure, or postpones recovery of an
already admitted command. Source-only image preparation uses a separately named
384 MiB admission allowance; it is a preflight allowance, not a measured build
peak or a new Docker enforcement claim. No persistent permit or cached PASS can
authorize a later subprocess. Use the existing delivery owner to serialize its
operations; this is additional-work admission, not a whole-machine reservation.

The actual Windows-plus-WSL probe on December 3 at 00:49 UTC observed about
1.14 GiB Windows available versus 5.0 GiB Linux available and refused an
additional 384 MiB job. No work was launched by that probe. Windows kernel-pool
sampling independently found approximately 730 MiB under `FMfn`, 302 MiB under
`File` and 254 MiB under `DAL3`. These are allocation-tag measurements, not proof
of a particular driver leak. Existing whole-machine residency is still an
operational constraint; the code repair prevents Linux-only admission from
adding avoidable pressure and does not claim to release other owners' memory.

The adjacent resource-measurement launcher must use the same fresh admission
before starting its database and before launching its measured Compose phase.
The requested service's declared byte ceiling supplies the budget. On WSL its
Linux samples are guest evidence: without continuous Windows samples the phase
report must leave whole-host minimum memory unmeasured, retaining the guest
minimum separately. A successful admission sample does not certify headroom
throughout a later run. Existing non-WSL Linux measurement remains unchanged.

## Qualification

Reproduce the original ACK gap, DEFERRED feed refusal, cross-transaction revision
lock and health renewal transition before fixing them. Use private PostgreSQL,
signed native records, original clocks and a pinned Python 3.12 lens. Qualify
adjacent negative/UNKNOWN, stopped/replaced owner, expiry, concurrency, rollback,
malformed catalog and foreign-resource cases. Execute guard-removal falsifiers.
Retain all original source inventories and economic witnesses; qualify the new
complete source closure rather than repinning historical financial fixtures.
Use targeted tests; required PR CI remains the release gate.
## Invalidation counting

The replacement DML triggers run once per affected row, deferred until commit.
Multi-row source writes can therefore advance the existing counter more than
once; this conservatively invalidates the same subjects. A statement affecting
no rows has no source change to invalidate. Immediate TRUNCATE invalidation and
all account/PAPER-only invalidation remain in force. No consumer may infer a
source row count from these counters. The account-only +1 witness still requires
its exact independent append and physical row-version checks.
