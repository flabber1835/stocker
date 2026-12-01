# December 1 close classification transport

Decision, 2026-12-01, before implementation. At 21:00:23.688578Z the sole
close acquisition job `04eb5d3c-1666-4fa0-ba48-7ee105f8b921` was refused at
`TICKERS.FIGI.8`: the decoded successful HTTP response was not an array with
exactly one result per requested asset. The original invalid body and its
cardinality were not retained. A separately timestamped diagnostic replay of
the exact retained 100-job batch at 21:03:19Z returned HTTP 200 and 100 results.
This shows that the request is not deterministically invalid; it does not
reconstruct the original provider response.

Keep the exact response cardinality guard. Treat an unexpected successful
response shape or count as an unavailable transport observation within the
existing four-attempt mapping loop. Retry the identical request with the
existing finite backoff and provider pacing, always under the caller's original
acquisition budget. Exhaustion remains unavailable; it admits no classifications
and uses the existing bounded source-recovery path. Do not pad, truncate, zip
partial results, infer missing classifications, or substitute old source data.
Malformed JSON, oversized bodies, invalid classification content and permanent
HTTP refusals retain their existing refusal behavior. Only a complete successful
response supplies retained content and observation evidence.

The close trace also reported zero requests, response bytes and HTTP time for
OpenFIGI acquisition, including successfully committed batches. Its transport
does not populate the shared per-part request metrics. Record its requests,
retries, response bytes, rate limits, pacing, HTTP, decode and backoff timings
using the existing diagnostic accumulator. This adds no validation traversal,
financial state or source authority. Keep credentials and provider payloads out
of errors and progress diagnostics.

The classifier and transport share a compiler module. Preserve the installed
economic contribution only for this exact client-only successor in the current
manifest reader, after its existing dependency and port checks. Keep the
historical provider-retirement profile immutable. Prove every non-client
definition and the client's initialization against independently fetched main
`a88a403b`; retain its complete runtime inventory and all earlier inventories.
Dependencies, classification policy and price domains stay exact. Unknown
neighboring source bytes must retain their changed economic/runtime identity.
Reauthenticate the manifest reader and complete release seal; this grants no
financial authority.

Qualification must reproduce invalid shape/count followed by a complete
response, repeated invalid responses, the original deadline expiring during
backoff, permanent refusal and independent per-result classification rejection.
Count requests and match every retried request byte-for-byte; evidence must
hash only the accepted response. Execute omission falsifiers for the cardinality
guard and the retry. Preserve PAPER-only execution, the canonical book and
command journal, explicit UNKNOWN outcomes and long-only/unlevered guards.

The initial boundary blue status was separate: the recorded broker observation
expired at 21:00Z while the new close cycle was discovered. It returned to green
under a live preflight callback; a new broker observation at 21:00:37.612379Z
then established the next original observation deadline. The subsequent red
status correctly reported the actual source refusal and critical worker latch.
Do not acknowledge that failure or relax its source guard to restore a color.

## Qualification

The new recovery oracle failed against the installed immediate refusal before
implementation. The final sealed Python 3.12/Linux cohort passed 61 tests in
125.23 seconds, including both real private PostgreSQL recovery paths and three
economic-boundary checks:

```text
python -B -m pytest -q -p no:cacheprovider --tb=short -x
tests/sentinel/test_openfigi.py
tests/sentinel/test_openfigi_response_recovery.py
tests/sentinel/test_close_openfigi_source_handover.py
tests/sentinel/test_alpaca_operational_snapshot.py::test_real_figi_count_retry_keeps_one_job_and_never_commits_partial_classifications
tests/sentinel/test_economic_implementation_boundary.py::test_operational_sources_are_not_read_as_economic_contributors
tests/sentinel/test_economic_implementation_boundary.py::test_retired_supersession_reader_preserves_only_the_reviewed_economic_identity
tests/sentinel/test_economic_implementation_boundary.py::test_pure_economic_contracts_cannot_import_operational_owners
```

The final Windows Python 3.12 source/transport cohort passed 87 tests in 20.80
seconds, retaining the preceding two release inventories and complete-package
refusal controls. The Linux socket, provider-budget and economic-boundary cohort
passed 35 tests in 49.17 seconds. The broader private acquisition cohort had
already passed 89 tests in 348.58 seconds before finalizing the current reader
witness; the final 61-case run repeated the changed recovery and identity cases.
The Windows localhost cohort was stopped after its socket fixture stalled; its
Linux counterpart passed. No stopped run is counted as a pass.

Executed omission falsifiers detected the removed cardinality guard, removed
retry, missing request counter, changed classification policy and missing exact
economic-successor hash guard. The final economic contribution hash remains
`72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6`,
equal to the independently inspected installed source. The retained installed
inventory is 540 Python modules, closure
`aaa641cb5e9099e817a1d447a94152b4230cc9d4f294950559ecf30e3e50dbd4`.
Historical provider-retirement bytes are unchanged. Syntax parsing and
`git diff --check` pass. This qualification does not merge, install, activate,
clear the current incident, or mutate the production book or journal.
