# Idle display composition

The verifier owns a broker-free display projection. The operating design separates long-lived collected facts, current liveness and signed publication. The panel continues to show the original clocks for account, broker, canonical book and verification evidence. The signed public snapshot keeps its existing expiry and publication fences.

The full builder currently starts a separate read transaction for each field. Its runtime, automation and operator facts will instead share one short, read-only repeatable-read snapshot in the existing composition worker. These readers run sequentially inside that frame. The worker checks its input coordinates before and after the build as before. No transaction is retained during an idle wait, before composing the three database readers, or over publication. Separate readers for signed receipts, filesystem observation and the feed pin retain their own boundaries. In particular, the feed pin needs fresh snapshots across contention retries.

One server-side statement timeout and one read-only savepoint apply throughout the frame. A failed fact rolls back to the savepoint inside the same snapshot. A later fact can still report its own result. A broken connection or escaped transaction refuses the coherent frame and is handled by the existing collection failure path. Unsupported connection types keep their existing independent reads. The frame shares transaction setup. Each fact still applies its own clock and semantic validation.

When a completed composition proves normal scheduled PAPER waiting, no working orders or active or uncertain commands, and the next market/opening boundary is more than two minutes away, an ordinary timer renewal may start nine seconds before the same private expiry. This uses a seven-second lead plus the existing two-second margin. Admit this lead only after a completed call of at most four seconds. Both the private and public expiries keep their original bounds. The actual twenty-second collection timeout remains unchanged. An unexpected slow call can cause the dashboard to show unavailable when the previous result expires. Rebuild earlier when the fast native publication rejects a changed dependency. An active shadow worker, pending intervention, current warning with no scheduled explanation, or any crossed clock retains ordinary scheduling.

The composition child's bounded result protocol carries this scheduling hint as an optional boolean `scheduled_wait` on successful publication. It carries no proof material and grants no publication authority. Failed or superseded calls cannot request the later renewal. All existing fields retain their original validation.

Every completed negative composition and parent-side collection failure wakes the fast publisher. On a parent-side failure, report any error recording the negative outcome and retry the composition at the ordinary interval. A filesystem or signing failure must not terminate the composition loop. If the negative file cannot be written, the fast callback can only consume existing authenticated material under its original expiry and native fences.

FULL replaces its private authenticated result with a fresh signed generation, including on failure or when the logical content happens to match. The authoritative generation is a single signed `COMPOSITION` head in the existing operational receipt table. Its scope is independent of financial receipts and diagnostics. It binds the exact private artifact digest, owner, instance and original expiry. FULL finishes source reads and prepares bounded temporary bytes first. It then takes an owner table `ROW SHARE` lock and confirms the current unexpired owner's row under `FOR SHARE`. PostgreSQL bounds the lock wait at 250 milliseconds per lock and the statement at 500 milliseconds. FULL updates the small generation head, atomically replaces local bytes, then commits the head. If the file is replaced without a committed matching head, the orphan cannot be published. A later owned FULL attempt replaces it. Only one artifact filename per owner and one durable head row are used.

The fast transaction retains its existing owner `EXCLUSIVE` lock and its existing owner-before-input lock order. After those native checks, it compares the sampled artifact digest with the authenticated committed head before any review or dashboard write. It holds the lock through commit or rollback, including when PostgreSQL must settle the transaction after client loss. A process-only file lock cannot provide that ordering after its owner dies. An owner lock alone also cannot order a file write after its SQL connection disappears. All signed dashboard and review writes still belong to the fast publisher. A replacement committed first supersedes the older positive or negative attempt without recording review. An already fenced fast transaction may finish first, under the previously recorded expiry. A new verifier owner still fences an old process through the durable owner row even when their local files are independent. This uses the existing typed receipt columns and does not change schema, backup policy or broker access. Tests cover both commit orders, negative and positive replacements, a lost FULL commit, attempted owner takeover, bounded contention, and unchanged original expiry.

Serialize the two parent threads' operations on the shared registry of unreaped worker handles. The registry lock protects only registration, process status polling, zero-time joins and disposal of handles already observed exited. Worker startup, kill and bounded waits occur outside it. The registry lock is never held during database work or composition file publication.

True publication-only composition depends on explicit owners for supplemental display inputs. The SHADOW and PAPER heads already cover canonical state, plan, command and authority inputs, but they do not own backup progress, alert outbox and subscription outcomes, source acquisition progress or all issuer and runtime diagnostic rows. The existing fast publisher also deliberately samples leader, dispatcher and shadow liveness at their original clocks. Before eliminating the remaining periodic source read, assign each uncovered input a durable change marker or its own dated producer fact, verify the marker in the signed publication fence, and qualify every writer. This phase retains the bounded timer for those inputs.

Qualification measures the actual read count and the property that a canceled read does not prevent later facts. Tests exercise a changed input, failure, or near deadline bypassing the parked renewal lead, and verify the ordinary succession wake remains in place. Qualification and profiling use the installed local image before a PR.
# Database connections for composition input checks

The composition worker reads its starting coordinates in a fresh read-only
repeatable-read transaction. It can borrow the idle connection left by its
previous final check. After building the panel it opens a new connection to
the selected database and checks the closing coordinates in a new snapshot.
This preserves resolution of the configured endpoint before publication.
Both reads roll back before returning. An unsuccessful rollback discards the
connection. The worker closes its one retained connection on exit. Direct
one-shot calls continue to open and close their own connections.
If the server disconnected the borrowed session while idle, the initial
read can restart once on a new connection inside the worker's original
deadline. A timeout on a healthy session follows the ordinary failure path.

The dashboard context binds physical database identity, account binding and
verifier owner. Sample these three inputs in one statement and use the same
binding checks and canonical encoding as operator review. A missing owner
keeps its existing null representation. An unbound account still refuses
the read. This also gives callers using read committed a coherent sample.
