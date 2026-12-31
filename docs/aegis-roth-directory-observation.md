# Roth 5.29 — one after-hours directory comparison

The 5.26 prepared-connection trial missed the two-second freshness condition.
Local compression tests do not establish which encoding the broker will return.
Measure the two directory responses in isolation. This observation cannot prove
execution readiness, change the freshness rule or authorize orders.

## Scope and lifetime

Retain the previous sealed installations and reuse the reviewed timing harness
in a separate, single-use 5.29 package and AegisSvc task. Permit one attempt
on December 31, from 21:47 UTC through, but excluding, January 1 at 08:00 UTC
(Pacific midnight). Require the independent December 31 close, verified NAS
recovery, January 4 next session, the original December 30 seed, the established
account binding and a quiet interval between regular reader runs. The operator
runs the held funding rehearsal first. Do not consume or reuse its attestation.
Use a durable claim before starting the observation, no triggers, no retries,
no adjustments to existing tasks, and retire the one-time task only after
verifying its identity, disabled state and known outcome. Preserve the claim,
package and any receipt even on failure. Leave an ambiguous launch disabled
for review. Use Windows PowerShell 5.1 for both the worker and installer,
including integer typing of the canonical JSON receipts.

Use one prepared TLS connection. Request the account once, enforce the existing
held identity and account guards, then read the full active US equity directory
twice in fixed order, requesting identity followed by gzip. No clock, quote,
order, transfer, activity or other endpoints. No redirects or reconnects. Reject
malformed or ambiguous responses and cap both transmitted and expanded body
sizes at 9,999,999 bytes. Require a complete single gzip member if compressed.
An identity response to the second GET is a valid negative observation.
Validate both directories independently against all selected instruments
including BIL. Require matching selected identities and equal row counts.

## Disclosure and interpretation

Only return the following fields in order, within the existing held wrapper.
An identity conflict retains the existing conflict-only handling.

```
calls assets rows1 rows2 gzip setup_ms account_ms headers1_ms body1_ms validate1_ms headers2_ms body2_ms validate2_ms bytes1 bytes2 decoded2 total_ms
```

Require exactly three calls, 1–21 selected assets, and equal row counts from
the selection size through 100,000. The gzip flag is a boolean for the actual
second response. The three byte counts are positive body sizes excluding HTTP
framing. The last two agree for identity. Measure setup, account, request through
headers, body read, and decode plus validation using a monotonic clock. Round
each contiguous interval and the full duration up to milliseconds (1–60,000).
The eight intervals sum to the total plus zero through seven milliseconds.
Release no payloads, identifiers, raw errors, positions or balances. The two
observations share a connection in fixed order, so timing differences alone
cannot establish a causal speedup. No result alters the recurring reader,
trading hold, market history, account or recovery state.
