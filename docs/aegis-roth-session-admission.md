# 5.56 · Admission of a compound session in the offline Roth ledger

An independently restored predecessor proves what can be recovered now.
In a disposable test, a valid prior session still allowed another idle
session to cross the history size limit. Publication then failed. In a
separate measurement after 252 sessions the full check inside the next
claim took about 1.43 s. A 1.5 s account read plus that work would exceed
the two-second freshness limit. Keep the limit and full verification.

## Opening the next day

Use a distinct callback entry point, dispatch.begin_next, for the first
claim on a later compound date. The existing begin handles formation,
fixed-cap fixtures and the purchase phase of a same-day rotation. Reject
a later compound first claim there. A caller cannot supply a previously
validated token, earlier account snapshot or an alternative recovery.
No code here authorizes a broker order. Use only test databases.

Keep the single-writer lock for the complete operation and use the
[transaction-local evidence checks](aegis-roth-recheck.md). Validate
the entire preceding journal with the independently restored checkpoint,
the latest confirmation, date, market lineage and all prior fills. Reject
an unfinished rotation. Check the pin, immutable object and complete
database witness again before the first observation. No reusable cache.
Leave manual stop available during acquisition. Take a UTC start time
inside the opening window, request fresh account and inventory data and
check any required sale-proceeds permission. Reacquire the gate for
update and recheck the complete witness before recording a claim.
Refuse changed data, an intervening stop, evidence preceding the read,
reversed clocks or an elapsed interval over two seconds. Revalidate after
provisional writes, including the opening cutoff, permission, rotation
capacity and independent archive. After the final clock callback require
all earlier row versions to remain intact, with only one new stage, one
opening and the corresponding pairs of intent and delivery rows. Require
the provisional rows themselves to be identical across the last clock
and archive checks. Keep a separate elapsed-time floor from the local
monotonic clock through the final readback. Use the later of that
estimate and the supplied UTC clock. Neither clock may extend the
opening, rotation or freshness deadline. Roll back on failure. Recheck the account again at
submission and confirmation as before. External
storage would require serialized writers and bounded access.

## Capacity before committing new identities

For compound sessions only, measure the journal including the provisional
stage, under the writer lock in the caller's transaction. Cover formation,
ordinary idle and invested claims, both legs of a rotation and a quiet
continuation. Refuse before commit when space is insufficient. Leave
reconciliation, receipt recording, stop handling, previous-format
restores and fixed-cap tests independent of admission.

Use the existing event, inner history, outer execution archive and sealed
object limits. Budget PostgreSQL JSON text bytes plus array separators
and framing. Reserve two 512-byte receipt events per order for a partial
and terminal update. Before a sale reserve a second stage of 64 KiB for
the planned replacements, including evidence of all sales, plus the
replacement orders and their receipts. The stage allowance covers the
bounded 41 plan lines and holdings, 21 sales and request identifiers.
Check actual utilization again at the second claim. Include room for
delivery observations, confirmations and the checkpoint header.
The 5.59 rule below supersedes the two-receipt estimate for new claims.
A refusal never edits earlier history or treats an unknown result as a
failure. A quiet refusal follows its existing stop path.

These are conservative admission budgets for the exercised lifecycle.
Additional distinct partial receipts can exceed that budget. Never
discard evidence to fit it. The guard cannot establish physical free
space or guarantee a future restore. Long-term continuity across the
fixed limits requires independently verified segments. Do not silently
raise limits, remove history or enable trading.

## 5.59 · Protect recovery space while orders are in progress

A submission can return a partial fill and each of the four planned
rotation polls can advance it. Budget five distinct receipt events for
every untouched order in either leg. At admission and again before
each new submission, keep one additional full pacing batch (150 events)
for unexpected updates on the single order that can be in flight.
Charge 512 bytes plus an array separator for each possible receipt,
and allow 4 KiB in the outer journal for one incident with the previous
and incoming observations. Include the same costs when sizing the
sealed object. Idle stages have no orders and need no such allowance.
These are storage allowances only. The pacing rules and polling behavior
stay unchanged.

Measure actual usage under the exclusive writer before the first lookup
of an untouched command, outside the timed account read. Include the
remaining commands and, during sales, all planned purchases and their
stage. If the reserve cannot be renewed, persist a recovery_capacity
stop before contacting the simulated peer. Preserve an earlier stop.
The command stays unattempted. Never apply this check to a pending
order, its lookups, a terminal confirmation, a capture or a restore.
The last order can use the extra space to finish. A later claim must
pass admission again. Keep recording all returned evidence, even when
an exceptional burst exceeds the reserve.

This protects a bounded burst using the existing archive format.
Repeated incidents, unlimited late fills, storage failure and long-term
rollover remain separate risks. The offline adapter stays disarmed.

## Qualification

Use disposable PostgreSQL and simulated accounts. Cover stale and changed
references, altered earlier rows, timing and manual stops. Verify refusal
before a sale that fits alone but cannot reserve both legs, subsequent
purchase refusal, idle and quiet cases, independent restores and the
complete 20-stock to BIL round trip. Measure long histories separately
from CI. No new credentials, installed task, provider calls or activation.
