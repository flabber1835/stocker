# December 2 opening evidence handoffs

Decision before implementation, December 2, 2026. The retained installed
`d552697bac80` opening succeeded once at 14:31:58.654959Z without new orders.
The 51.258-second gateway and 3.212-second shadow check improved on the prior
opening; the trace establishes no duplicate acquisition/execution, OOM, restart
or sustained database blocking. Preserve the existing guards and work budgets.

The five sampled blue intervals began around 14:28:04, 14:29:04, 14:31:04,
14:31:34 and 14:31:59Z. The 14:30:04 sample was green; five-second server
sampling cannot rule out a shorter client transition at the bell. Initial
receipt admission, execution start and completion can still require dated blue
checking while new evidence is unavailable. Removing necessary verification
or lengthening proof validity is not a remedy for that truthful status.

Automation peaked at 811.7 MiB of 2048, verifier at 870.6 MiB of 1024,
shadow at 493.7 MiB of 2048 and account collector at 135.5 MiB of 512.
Host available memory stayed above 4672 MiB and the opening pressure cleared.
These observations do not establish a leak or justify weakening verification;
finite samples also do not prove the absence of every redundant operation.

## Expiry is not a new execution failure

The dashboard recorder sampled a still-WAITING_OPEN view at
14:31:00.181645Z, just after the broker and scheduled historical PAPER rows
expired. It appended FAILED/REVIEW at 14:31:00.190876Z. The executing view
resolved those conditions at 14:31:05.864957Z, but the history correctly remained
unacknowledged. Automatically acknowledging or deleting that history would hide
the initiating defect.

Reject and recollect this narrowly identified due-boundary composition before
it reaches review publication. Admission requires the current enabled local
PAPER waiting plan, exact matching native opening schedule, current independent
account/source/authority/worker capabilities, the original due-bound broker and
scheduled PAPER rows, and no explicit adverse evidence. Both SCHEDULED and
SCHEDULED_WITH_HISTORY have the same native due boundary; preserve each one's
original OK/WARN classification when admitting recollection. The bound
is the original scheduled execution instant plus the existing thirty-second
display window; it is not restarted by polling or a fresh composition. A
missing/changed identity, raw failure/UNKNOWN, unrelated expiry or exhausted
bound follows the existing incident path. Strict financial and machine status
remain unavailable during the handoff. No expired positive becomes current and
no observation, callback, lease, proof or execution deadline is extended.

Qualify actual signed composition/review rollback as well as pure clock
boundaries. A stalled WAITING_OPEN state beyond the original bound must still
produce its real failure. Known negative evidence must publish immediately.
Apply the same checks at initial composition and the final publication handoff.

## Retain the original opening receipt

Native account rows 51574--51576 establish the pre-open metadata changes:
the 14:28 sample added a validated opening receipt, and the 14:29 sample
removed it. Cash, buying power and native flags were unchanged; equity changed.
`opening_display.collect` found the still-current receipt but returned None,
so the next account INSERT dropped the flag and unnecessarily invalidated the
PAPER display subject again.

Return the existing typed receipt while its original scope and freshness checks
pass, then persist it through the existing publication recheck. Retain its
original observed_at, scope, clean anchor and expiry; issue no extra broker
read. A changed plan, fence, control, binding or reconciliation, stale/future
receipt or execution start still refuses reuse. Preserve the existing complete
account-row trigger and financial revision behavior. Initial receipt addition
can still require a fresh financial verification; label a bounded pre-open
account handoff explicitly rather than implying an unidentified outage.

## Attributable account-read deadlines

The prior evening's one TimeoutError was recovered by the next scheduled
collection. Its retained record identifies COLLECT_ACCOUNT but cannot identify
which read consumed the eight-second budget or establish provider/network/local
scheduling as the initiating cause. Do not infer an outage or increase a timeout
from that missing evidence.

Preserve the original eight-second account-read budget, sixty-second poll,
publication and outer worker budgets, incident identities, warning severity and
immutable outbox payloads. Add a closed, bounded, nonblocking diagnostic for a
future timed-out account collection: first/second account observation, native
order or reservation read, elapsed milliseconds and original budget. No URL,
message/repr, account value, credential or provider body may enter it. Capture
the phase before cancellation cleanup can replace the initiating fact. Failed
diagnostic emission must not alter exception classification, retries, sample
publication or financial authority. This repairs attribution; it does not claim
to reconstruct the old provider/network cause.

Use one event-loop deadline callback, cancelled when the read finishes. It
captures and emits the closed phase before provider cancellation cleanup; no
extra task, thread, process, polling loop or blocking log fallback is introduced.
An earlier dependency TimeoutError emits the same safe phase without copying
the exception message. Both paths emit at most once per collection.

## Delivery and safety

Preserve PAPER-only operation, the canonical book and command journal, explicit
UNKNOWN handling, long-only/unlevered guards, backup policy and protected
backtests. Use targeted private PostgreSQL and synthetic async-provider tests,
including executed omission falsifiers. Seal the exact complete runtime and
retain the independently verified `d552697bac80b7ffd43bf22116ba3e0a52cd84af`
predecessor before PR delivery. Development does not change the running release.

## Similar close paths

Close publication already uses typed source-publication/shadow-attestation
progress, matching session and subject, current worker capabilities and the
original signed display bound. Its final publisher recomputes dependent feed
status from current receipts. Keep those contracts: unrelated source changes,
negative receipts, dead workers, missing subjects and exhausted deadlines must
not borrow a normal transition's explanation or extend a positive proof.

The opening-only recollection guard does not apply to a future next-session
plan at the close. Qualify the existing close signed handoff, producer-clock,
dependency-reprojection and boundary-delivery falsifiers with the opening
regressions. This is code/fixture qualification; it does not claim observation
of a future installed close.

## Qualification

The final sealed candidate passed 553 targeted tests with no failures, errors
or skips, in 1211.73 seconds under Python 3.12, one CPU, 1 GiB RAM with swap
disabled and no network. All broker reads were synthetic and PostgreSQL was
private. The two warnings were the existing Starlette/httpx deprecation and
record_property/xunit2 compatibility warning. Actual container exit was zero;
the complete log and JUnit were retained through completion. This is not a
production performance claim.

Coverage includes both scheduled PAPER classifications at initial composition
and final signed publication, the retained December 2 clock replay, real
review rollback, stalled/negative evidence, original-bound exhaustion,
receipt retention and its omission falsifier, first/second account/native
orders/reservation timeout phases, pre-cleanup capture and its omission
falsifier, diagnostic delivery failure/privacy, account reservation and
identity guards, signed close delivery and dependent feed reprojection.
Exact commands are recorded in the PR description. Wealth Core and the full
local suite were not run.

The complete 540-module candidate closure is
`f0d011dfe8a8180858f5cda9e0b6c25fcc65e8ecb28011d441a3e1bc160de941`;
the profile SHA256 is
`9793610abc75d13911cf2c14cdae7deaa46b77dc1e30eb501ec258fdd191a8eb`.
All retained predecessor pins and economic identity remain unchanged. Every
single-module mutation was refused during seal generation. The independent
AST witness uses archived verified-base bytes and the same Python 3.12 parser
as qualification. Runtime source/profile bytes remained unchanged throughout
the final run. Complete log SHA256:
`6f8480c6790bed07702cb6e91dcc781f02fabda72b5a3701523c5f8ed495940a`.

Required GitHub CI remains the merge/release gate. Qualification made no
installed release, control, book, journal or ACK changes.
