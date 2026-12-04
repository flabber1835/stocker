# December 3 opening resource and delivery repairs

Decision: 2026-12-03. The installed `53780fb` PAPER opening succeeded with no
orders, but the retained observations exposed verifier quota contention, repeated
identity construction and an ambiguous browser transition at evidence expiry.
Installation is on hold. These changes require a reviewed PR and qualification;
they do not change the installed account or authorize a deployment.

## Numeric worker ownership

The verifier has 0.5 CPU and 1 GiB. Its observed processes loaded OpenBLAS with
16–18 threads apiece; its active quota periods were throttled 59% overall and
94% in the worst sampled interval. Bound OpenBLAS, OpenMP, MKL and NumExpr to
one thread in the verifier service environment before Python imports. Children
inherit those limits. Keep the CPU and memory ceilings, finite worker deadlines
and independent proof ownership. Do not change global host settings or other
workloads. Thread counts alone do not prove every thread was busy; retain
bounded native measurements instead of promising zero throttling.

The backed installer must admit this configuration only as an exact new edge
from the installed `2a432cce…` Compose bytes to the reviewed `9ba729db…` bytes.
Keep all historical digest pins unchanged. Require the four one-thread entries
inside the sole verifier environment, the unchanged surrounding file, normal
qualified source digest and explicit allowed delta. Exercise refusal of other
services, thread values, memory/CPU changes, credentials, altered predecessors
and unqualified/unapproved requests, plus idempotent candidate resume. Historical
LIVE observer/configuration tests must use their original Compose endpoint;
they do not inherit unrelated future edits merely by reading the current file.
This installs no configuration during qualification and does not lift the hold.

## One authenticated identity construction per reference read

`protected_limits.build_references` constructs the effective-session identity
authorities, then calls `feed_inputs.resolver`, which constructs the same
authorities again in the same pinned read transaction. Extract the resolver
assembly into a private helper consuming the just-built tuple. The public
resolver continues to acquire its own authorities. The reference reader still
authenticates the exact publication and reads RAW prices on every invocation;
no account, funding, quote, signed authority or successful permission is cached.
Initial/final projection and recovery remain separate observations. Prove one
identity construction per read, identical provider IDs and refusal behavior,
and a new construction for every later read. Do not infer that all 64 seconds
of the opening were caused by this duplication.

## Browser progress is separate from current evidence

Both 6:30 and 6:31 hard boundaries expired recorded snapshots. The bell handoff
preserved independently current display facts at 6:30; the execution transition
changed PAPER evidence at 6:31. Neither expiry should be removed or renewed.
During an already-owned, online, bounded refresh, describe the dated view as
amber refresh progress. Preserve checking/last-known styling on the rows and
their original clocks. Keep known red/amber warnings. On exhausted transport,
offline state, malformed evidence or an unowned refresh, preserve the existing
unavailable/checking behavior. The same browser path applies at close; no
calendar guess or new trading authority is introduced.

## Qualification and remaining observations

Run focused identity/reference, opening/closing snapshot, browser ownership,
expiry, negative-evidence and compose resource tests with guard-removal
falsifiers. Measure the numeric import/worker footprint in an isolated bounded
container using the pinned dependency image. Retain exact source/test hashes,
native limits, cgroup counters, exit/OOM evidence and cleanup. Obtain fresh
whole-host admission for each additional local container; use actual CI when
host headroom refuses. Preserve all retained source closures and economic
identity through the canonical source-history handoff.

The independent definition witness must compare the retained base and candidate
under the same Python interpreter. Preserve the original digest pins and retain
the three exact base source files, authenticated by their existing SHA256s;
Python 3.12 and 3.14 format `ast.dump` differently. Compare the remaining ASTs
after removing only the documented definitions, and falsify that comparison
with an undocumented top-level change. The current source checker authenticates
the complete current candidate, so historical-edge tests must translate that
candidate to the retained target. A historical inventory alone must not acquire
current-candidate authority merely by being supplied to the current checker.

Windows memory pressure was independently observed. PostgreSQL raw usage
included substantial file/shared memory and application bursts subsided. These
observations do not establish a host/kernel leak or a database defect. No cache
reclamation, host reset, protected workload access or arbitrary database tuning
is selected. Minute samples and bounded log tails cannot certify the absence of
brief UI transitions, SQL hotspots or future performance failures.
