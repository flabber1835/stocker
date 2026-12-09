# December 7 close and dashboard follow-up

The phone showed stale state at 12:37, 12:58 and 1:13 Pacific. The loopback
trace saw current responses in the first two windows and a displayable amber
response with some evidence being revalidated in the third. The phone and the
loopback used different transport paths. The trace cannot identify what
happened to a particular phone request.

Keep the PostgreSQL journal and the fenced worker design. Let the shadow
supervisor use the earliest durable retry for its current close when one of
its workers exits with source availability pending. The hint is read under
a short budget, matches the calendar session and current predecessor, and
may only bring forward the next ordinary supervised attempt. Job admission
and its original deadline still govern claim and execution.

The close trace recorded a released scheduler heartbeat aging from 30 to
nearly 39 seconds while its 38-second watchdog was still in force. Give
the scheduler progress loop more margin and bound the marker write's lock
and statement waits. Keep the same maximum progress age and financial
lease predicates. Recheck health across a changed close publisher using
the new independently authenticated projection within the original
probe budget. An ambiguous transition still refuses.

The dashboard currently authenticates several sources per HTTP request,
then serializes HTML which the browser parses and merges. It also carries
financial freshness and transport recovery through the same document clock.
This increases work under contention and makes short evidence windows
especially visible on a suspended mobile browser. Keep FastAPI, Postgres
and a small standards-based web client. Correct the browser's refresh
timer ownership and response classification first. The renderer should
retry an early timer wake at the original deadline, and use absolute
evidence expiry across device suspension. A malformed local response is
reported as a dashboard response failure.

Move the dashboard to a background-owned, versioned display projection
served through a compact endpoint that performs no financial recomputation
or request-time history scans. The browser should have one visible-session
refresh owner, read the latest version on resume, and render each section
with its own evidence timestamp and expiry. Preserve current negative
evidence precedence and require strict independent review proof for review
actions. Benchmark the projection reader and the running host before and
after retiring the old HTML transport. A replacement frontend framework
would leave those database and delivery dependencies in place. Streaming
can later invalidate an already loaded projection, but mobile resume still
needs a normal bounded snapshot request.

The first migration should keep the current server-rendered page as a
fallback and switch the foreground refresh to one compact snapshot.
Compare the two projections on the same close and test handset suspension,
network transitions, slow bodies and interrupted replies. Track time to a
usable view, false stale transitions, SQL work per refresh and the time
until a negative status reaches the screen. Keep the data request
independent of the page shell and use the existing health history endpoints
for detailed evidence. Use conditional requests when the representation
and the original evidence expiry are stable.
[HTTP conditional requests](https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Conditional_requests)

An event stream adds connection and reconnect state across the same mobile
and proxy path. A native client adds a distribution and maintenance path
while retaining the dependency on server-side current evidence. Foreground
HTTP recovery offers the shortest path to improving the observed failure
mode. Hidden documents may have throttled timers. The visible client
needs a bounded request on resume and elapsed-time checks.
[Page Visibility API](https://developer.mozilla.org/en-US/docs/Web/API/Page_Visibility_API) ·
[EventSource](https://developer.mozilla.org/en-US/docs/Web/API/EventSource)

Use the verifier's existing transaction-local catalog proof frame for the
HTTP projection reader. Repeated schema checks may reuse a native witness
only inside the same read-only snapshot and at its original expiry.

The close sample shows PostgreSQL and verifier CPU, repeated reads of
processed sessions and cycle events, and low Windows headroom. It cannot
attribute every short read or certify the idle target. Measure the
documented hour of counters-only idle and verify memory and swap during
real close and backup activity before selecting a different WSL budget.

## Combined local PAPER release

Use a separate versioned foreground endpoint for loaded dashboards. It
serves the current delivery projection with explicit metadata and named
HTML regions for the heading, overview, errors and details. The server
retains one renderer for these regions, and the client keeps the page shell,
device controls and open details. The version binds the controller and
renderer. An incompatible response triggers one ordinary navigation to
load the new controller. Existing clients keep their previously published
HTML protocol until they receive the new shell.

The endpoint rechecks the same bounded display proof as the current panel.
It has no collection or write authority. Its original region timestamps
and overall deadline govern delivery. The response is private, uncacheable
and capped at two MiB. The browser bounds the body during streaming, rejects
unexpected structure before applying it, and uses the existing single
foreground request owner across navigation, sleep and reconnect. Link
failure preserves dated values and the last verified warning. Review still
requires strict currentness and the existing signed acknowledgement token.
Keep the snapshot transport in the loaded dashboard controller. The backed
installer pins the installed service worker and its bundled launch page
as well as the push control. Their emitted bytes stay outside this change.

Qualify the new renderer and browser protocol on the same candidate as the
publisher retry, watchdog recovery and idle read changes. Use the backed
pre-open application handoff from the running release, then switch the
independent backup reader after the application has verified. Final checks
include the configured HTTPS route and the published snapshot's freshness,
original evidence and ready next-session plan.
