# December 31 held timing observations

## 5.24 · Cold connections

Measure the time for a single read-only pair of Roth account snapshots,
including two uncached bulk directories and one final clock reply. This is a
transport and consistency test outside the opening window. It cannot authorize
an order, serve as funding proof or replace any opening evidence. Keep
5.15, 5.19, the [5.20 comparison](aegis-roth-funding-rehearsal.md),
the 5.5 support tasks and all normal schedules unchanged. No manual market
updates, new subscriptions, telemetry or posting to another service.

## Host

Install a separate, reviewed, machine-local package under
`C:\ProgramData\AegisMaxRoth524`. Bind a manifest to the reviewed
build, existing service SID, active boot, original support and observer
proof, a unique run and SHA-256 of each file. Use the previous held
package permissions and protect the timing job from modification by
unprivileged users. Hold the new job to a single demand-only scheduled
task named `Aegis 5.24 Roth Timing` as the existing non-elevated
AegisSvc using the standard Windows password prompt. No retry or trigger.
Require reviewed administrative launch, prior host verification and a quiet
Session interval. The session uses its own normal cadence. Leave enough
space before the next one and require the same previous completion after
the observation. Verify the 5.15 healthy held observer, measure against the
existing December 30 seed for the December 31 session, and require unchanged
selection and boot with no stop or identity hold. Never bypass any account
identity conflict. Keep the existing protective identity stop if one occurs.

Never stage or request any account, key, identifier, sign-in information
or owner cash file for this exercise. The worker uses only the installed
protected binding and market access, private pipes, and current in-memory
observation. Do not send account information to the owner launcher, logs,
filenames, environment, command line, web app or backups. A restricted,
durable, create-once claim in the service profile must precede any access.
A timeout or ambiguous start consumes the run. Retain that claim and a
small private outcome. Disable the verified task after use, remove it on
clean completion and keep failed evidence. Never stop another process.

## Measurement

The only enabled day is December 31, 2026. Require at least two minutes of
clearance before 21:00 UTC and finish before that close. Abort on late
launch or reused work. Use the 5.9 read-only guest and installed 5.15
observer primitives. Pass verified reference assets including BIL from
the pinned 5.15 model. Reject stale, inconsistent or changed references.
There is no WSL registration, guest database write, new privileged
service, new code for order sending or extra key storage.

Use only HTTPS GET to the fixed Trading API host, no redirects or retry.
Check the expected Roth identity before auxiliary reads. For each of
two sequential batches observe the account and configuration, positions,
open orders, a single page of account activity since immediately before
the previous close and the active US equity directory. The two batches
must not overlap. Independent requests within a batch may run concurrently.
Then observe the clock. Never exceed 13 calls. Use bounded response sizes
and time, verify no pagination is required, and validate the returned
account, configuration, assets, holdings and activity. Require a stable
clean cash-only observation with no orders, positions or activities.
Missing transfer fields remain unknown and convey no approval.
Verify the actual session and clock, without changing the opening policy
or making a synthetic opening. Allow a slow successful read to be measured.

Measure elapsed monotonic time from before the first network request,
including connection setup, through the last response and validation.
Bound the observation by an independent wall clock and timeout. Round
milliseconds upward. Do not reset time on any reply. Only the two batch
durations, final clock duration, total duration, request count, directory
counts, checked asset count, and pass/fail can leave the guest. Require at
most 2,000 milliseconds for a pass. A validated but slower read remains a
timing failure. Invalid inputs or incomplete work fail closed with no raw
diagnostics. Single-sample latency is not a guarantee of opening latency.
The journal, dispatch, activity history and funding checks are outside
this timing exercise.

## Verification

Use synthetic providers only in CI. Test exact routes, request count, stale
or changed observations, host clock and boundary errors, asset ambiguity,
unknown transfer fields, malformed results and redaction. Exercise the
worker, package checks, session interval, task definition, receipt and
one-use boundary in isolation. Never use private inputs for regression tests.

## 5.26 · Separate prepared-connection observation

The original [5.24 timing test](https://github.com/flabber1835/stocker/pull/1233)
measured a cold start, two batches and the final clock. Its full interval was
2,212 ms. It failed the 2,000 ms limit and remains a failed sample. The
difference between the first and second batches cannot by itself establish
how much time went to connection setup.

For the separately approved second observation, advance the diagnostic code
in place and use a **different** sealed installation, identity claim and
task under `AegisMaxRoth526` and `Aegis 5.26 Roth Timing`. Leave the earlier
installed files, private results, task history and all recurring services
alone. Use the original holds, one-use protection, source checks, December 31
window and final deadline. Only the new diagnostic may run. No extra HTTP
request, retry, new subscription or cached response is permitted.

Prepare six independently owned verified HTTPS connections to the same
fixed broker host. Resolve names and negotiate TLS before sending any HTTP
request, account identifier, key, header or body. Allow parallel handshakes.
Require all connections to succeed and be open before starting the first
account request. A failed setup aborts without fetching any broker data.
Validate the time window again after setup. Keep the original overall
timeout. If a connection fails during a read, block without reconnecting.

Measure and return setup duration, two **fresh** sequential snapshot
durations, final clock duration, data interval and total elapsed time.
Start the data interval before the first request. Include validation through
the final clock in both intervals. Never move the first data timestamp to
a later request. The limit is 2,000 ms from the start of the data interval,
using exact monotonic duration rounded up to milliseconds. Return
`setup_ms`, `first_ms`, `second_ms`, `clock_ms`, `read_ms`, `total_ms`
and `passed` in this order after the original counts. The three rounded
read parts may exceed `read_ms` by zero to two milliseconds. The sum of
`setup_ms` and `read_ms` may exceed `total_ms` by zero or one millisecond.
All values must be positive bounded integers and agree through every
boundary. The pass flag applies only to data freshness in this observation.
Report full elapsed time independently, including whether it exceeded two
seconds. No timing result clears an execution or funding gate.

Use synthetic connections for tests. Verify connection setup order, no
data on a failed setup, independent timing limits, one-shot behavior,
redaction and refusal of contradictory results on each boundary.
