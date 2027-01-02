# Time admission for the first Roth basket

## Decision

In the paired simulator a late first claim could leave a partly invested
account. Starting the January 4 exercise at 06:40 Pacific with a fresh quiet
minute allowed 12 of 20 purchases before the next reservation crossed 06:45.
Reject an opening that already lacks room for the whole cash-funded basket.
Apply this to the first paired opening, including a BIL-only opening, and
to initial purchases in the separate one-instruction review sender. Neither
path has a real broker connection or authority. Preserve later entries,
rotations, sale-only instructions, unpaired exercises, the two-second
evidence limit, and the existing account and transfer checks.

## The time budget

Use the [paired trace](aegis-roth-paired-timing.md) with one purchase stage.
Count the entire sealed plan, one checkpoint, all purchase handoffs and the
final comparison. Each order keeps its original position in the fill
sequence. The time from fresh start to claim includes a quiet minute and
the claim read. The claim and each handoff must leave enough time both
for the rest of this trace and for the independent seven-second request
test at that point and every later handoff. The request test starts with
a fresh quiet minute and includes final confirmation. Determine the
latest times backwards so an earlier limit already pays for every later
veto. Equality is too late.

Derive separate exclusive deadlines for a fresh start, a verified claim
and each remaining purchase. Use the committed ordered suffix, advancing
only on a complete fill. A caller cannot shorten the plan by presenting
only the next order. In the [review sender](aegis-roth-sender-candidate.md)
there is no prior claim or pacing proof. Require the fresh-start deadline
through its only handoff, in addition to the caller's instruction deadline.
Preserve the original sealed request and cutoff for lookup.

## Failure and recovery

On a new paired first claim, check pending transfers first. Only a valid
bound purchase with fresh disarmed evidence can latch a formation time
stop. Leave no intents on refusal. Before sending any untouched purchase,
check the original issue time, including a stage from before this rule.
Recheck the remaining budget at the attempted timestamp, after checkpoint
validation, after marker commit and at the final delivery proof. A stop
before commit leaves the instruction untouched. A committed marker remains
lookup-only even if the exchange never received a request.

Retain old receipts, ordinary restore, pending lookup and final
confirmation. During a cold comparison of possible additional orders,
require both timely stage issuance and a feasible earliest handoff for
each hypothetical purchase. This comparison cannot establish actual
handoff time, write a receipt or lift a stop.

## Qualification

Exercise 1, 2, 20 and 21 purchases, a late launch and a start just inside
the exclusive boundary. Include elapsed time while the wall clock stalls,
previously marked orders, an older late claim and a lost database. Verify
the first 19-stock plus BIL allocation and restore on synthetic inputs.
Repeated historical delays are one scenario. They cannot guarantee a fill,
admit an actual service, replace the rolling request scheduler or establish
the time needed with a larger journal. An unexpected delay can still leave
an incomplete basket. No automatic catch-up is authorized.
