# Idle display composition

## December 8 dashboard read model

PostgreSQL owns the committed dashboard view and its producer inputs. The
plan owner supplies the dated plan, the collector supplies the dated account
observation, and the financial verifier owns its result and expiry. A local
service heartbeat can update its liveness row. It cannot refresh an account
observation, a plan or a financial result. The web reader displays those
source times even when the connection or current health is unavailable.

The background composition worker commits its bounded, signed input document
directly in the existing COMPOSITION receipt. The final publisher reads that
committed input and updates operator review and DASHBOARD in one transaction.
This replaces the temporary JSON file and its separate database digest. A
rollback leaves the old input readable, including after a lost commit reply.
A compact generation identifier and native row version fence both successful
and failed observations against replacements. Reader requests and worker
heartbeats never create plan proposals. Committed plan projections have their
own version and are populated on a miss during an owned composition.

The background full collector validates the input schema. Only the final publisher
renders the HTML and JSON to check a newly published public view, after applying
all overlays and operator review. An unchanged, previously checked public receipt
can be retained under its original expiry without rendering it again. A rendering
failure rolls back the review and positive publication together. The scheduler
receives the committed minimum of the source and owner expiries so its next
collection accounts for a short remaining owner lease.

The full and fast workers run independently because a slow account or
maintenance observation must allow a timely liveness update. Existing
periodic checks remain for data without a complete change notification.
Missing notifications and process restarts recover from the committed rows.
Account collection, backup, cleanup, and order recovery retain independent
due times. A stored display fact cannot authorize execution.

### What runs while an installed PAPER plan is waiting

| During a quiet period | Owner and reason for running |
| --- | --- |
| Saved orders and original dollar sizing | The verifier builds the future-plan card on a cache miss. Later collections check plan eligibility, source identity and dated tickers. A completed, replaced, ambiguous or disabled plan immediately loses eligibility. |
| Cash and equity | The execution collector obtains dated broker observations on its own schedule. A display or health check can reuse that observation until its own deadline. |
| Financial readiness | The financial verifier owns the signed PAPER and SHADOW results, their input revisions and expiry. A liveness heartbeat has no authority to renew them. |
| Opening, closing and uncertain executions | The automation scheduler keeps its market deadlines. Working orders or unresolved broker commands receive the active cadence. |
| Backup, retention and alerts | The existing services own their due work and can wake independently of dashboard traffic. Display status samples their source facts because their writers do not all publish change events. |
| Browser reopen | A previously populated device can immediately paint dated cards. A cold ordinary browser navigation can read eligible recorded facts within its fallback budget. The current status and acknowledgement wait for a current verified view. |

The broad collection timer still pays for observing sources that have independent
writers and no complete change signal. Eliminating that timer requires covering
those writers and their failure paths. The schema, original deadlines and dated
evidence give separate tests for what work can be skipped now.

The verifier owns a broker-free display projection. The operating design separates long-lived collected facts, current liveness and signed publication. The panel continues to show the original clocks for account, broker, canonical book and verification evidence. The signed public snapshot keeps its existing expiry and publication fences.

The full builder currently starts a separate read transaction for each field. Its runtime, automation and operator facts will instead share one short, read-only repeatable-read snapshot in the existing composition worker. These readers run sequentially inside that frame. The worker checks its input coordinates before and after the build as before. No transaction is retained during an idle wait, before composing the three database readers, or over publication. Separate readers for signed receipts, filesystem observation and the feed pin retain their own boundaries. In particular, the feed pin needs fresh snapshots across contention retries.

One server-side statement timeout and one read-only savepoint apply throughout the frame. A failed fact rolls back to the savepoint inside the same snapshot. A later fact can still report its own result. A broken connection or escaped transaction refuses the coherent frame and is handled by the existing collection failure path. Unsupported connection types keep their existing independent reads. The frame shares transaction setup. Each fact still applies its own clock and semantic validation.

When a completed composition proves normal scheduled PAPER waiting, no working orders or active or uncertain commands, and the next market/opening boundary is more than two minutes away, an ordinary timer renewal may start nine seconds before the same private expiry. This uses a seven-second lead plus the existing two-second margin. Admit this lead only after a completed call of at most four seconds. Both the private and public expiries keep their original bounds. The actual twenty-second collection timeout remains unchanged. An unexpected slow call can cause the dashboard to show unavailable when the previous result expires. Rebuild earlier when the fast native publication rejects a changed dependency. An active shadow worker, pending intervention, current warning with no scheduled explanation, or any crossed clock retains ordinary scheduling.

The composition child's bounded result protocol carries this scheduling hint as an optional boolean `scheduled_wait` on successful publication. It carries no proof material and grants no publication authority. Failed or superseded calls cannot request the later renewal. All existing fields retain their original validation.

Every completed negative composition and parent-side collection failure wakes the fast publisher. On a parent-side failure, report any error recording the negative outcome and retry the composition at the ordinary interval. Failure to store a negative observation leaves the previous committed observation usable only until its original expiry.

The full worker writes the signed observation under the owner's row share lock. The fast publisher checks the native version under the existing exclusive owner lock before writing review and dashboard in the same transaction. A replacement committed first supersedes an older attempt. If the fast publisher obtains the lock first, it can finish under the original expiry. These rules apply to positive and negative observations and to a lost commit reply.

Serialize the two parent threads' operations on the shared registry of unreaped worker handles. The registry lock protects only registration, process status polling, zero-time joins and disposal of handles already observed exited. Worker startup, kill and bounded waits occur outside it. The registry lock is never held during database work or composition publication.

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
