# 5.51 · Evidence for an independent close review

The [5.48 comparison](aegis-roth-paired-corrections.md) proves agreement
inside a private job and returns a fixed status. A status cannot identify the
ordered journal audit or the exact completed entry. The [5.49 recovery
policy](aegis-roth-replay-continuity.md) needs those values before a separate
release can be reviewed. This change prepares the two offline ends of that
handoff. It has no installed transport, command line, task, new receipt
directory, broker client or way to grant approval.

## Guest

Keep the original status-only function and its closed protocol. A separate
Python function in the isolated guest accepts the same verified inputs plus
the exact successful 5.48 result expected by an independent caller. Reject
other results before doing the work. Repeat the whole comparison, including
the strict refusal, prior ownership check, unaltered evidence, both private
builds, all 63 books, 60 voters and the detached restore. Require an unapproved
runtime before and after, including an older guest without a policy module.
The two checks must have the same cardinality. Do not construct evidence
on a failed comparison, late source change, cleanup failure or hold loss.
Derive both output hashes from the actual history bytes. Preserve review
order and member order with the journal encoder. Never convert a rehearsal
code, a cached response or an input file into a release approval.

Return only canonical ASCII JSON, at most 1024 bytes. Use the sorted flat
keys below, no extra fields or trailing newline.

| Field | Exact meaning |
| --- | --- |
| admitted, held, trading | false, true, false |
| books, voters | 63 and 60 |
| close, format, result | 2026-12-31, aegis-held-review/1 and the matching R548.ONE.63.60 or R548.TWO.63.60 |
| prior_shared, previous | Selected December 30 Shared frame hash and lineage |
| frame | Native day frame hash, including the three names and index |
| receipt, observation | Native receipt and observation identities in day.json |
| supplement | SHA-256 of the exact context.json bytes |
| reviews, lineage | SHA-256 of the encoded ordered audit and of the entire journal entry |
| shared_sha256 | Verified new Shared manifest frame hash |

All nine hashes must be lowercase nonzero SHA-256 values. Require the old
and new Shared hashes to differ and the new lineage to differ from the old.
No ticker list, observation, account data, exception text or paths may leave
the guest. Return fixed diagnostic codes only on failure. Do not widen the
existing 5.48 response limit or change the staged, reviewed Dell package.

## Host

The pure Node verifier takes the bounded guest bytes and already authenticated
custody inputs. Independently verify the exact 5.33 wire, the canonical
review.json bytes and their separately supplied hash, capture claim, December
30 selection and expected ESLT conflict. Check the sealed native frame and
recompute the supplement and the four input identities against the response.
Refuse alternate encodings, extra members, duplicate keys, a different prior
result or predecessor, malformed output pins and success flags implying any
authority. Return the canonical guest bytes only after matching independently
derived fields. Keep the SHA-256 of review.json with that record in future
custody. The host alone cannot prove the three output hashes. Another reviewed
build must reconstruct them from the same bytes.

## Boundaries and tests

A future authenticated host must verify the prior successful, single-use
5.48 job and matching source selection, claim, package, wire and private
receipt before and after a new, separately authorized one-time operation.
A caller-supplied string or hash cannot establish that custody. Preserve all
earlier records. Keep the protected host selection hash distinct from a
temporary in-process comparison hash. Never take new approvals from the
record. A separately reviewed release and compatible recovery image would
still have to verify the same input and output hashes and prove the ordinary
cold path before any market publication. No real date is admitted.

Use synthetic single and paired corrections. Falsify the prior status,
source, detached build, ordered review, release state and cleanup. Verify
the three output hashes independently in the temporary PostgreSQL test and
check real cross-language serialization with synthetic custody data. Verify
the unchanged status-only function with its original tests. Require the new
regressions by name in CI.
