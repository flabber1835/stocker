# Aegis Max opening qualification

Release 1 qualifies the existing Testudo PAPER opening. Keep the original
approval, posted-funds rules, per-dispatch authority checks, single-use
claims, lookup-only recovery and incident hold. Preserve the 09:32–09:45
Eastern window, the 512-request limit and the half-second read pacing.
No new service, account, submission path, credential or live authority.
The strategy and historical input corpus stay unchanged.

## Workloads and timing

Use the retained v7 independent and rolling execution traces to select
historical workloads. Count executed buys and sales separately. Keep the
distinction between a replay of historical order demand and a newly generated
decision. The retained simulation used a synthetic account and rescaled or
segmented histories. It cannot establish real-world execution or returns.

Rehearse the observed 20-order cash formation and the largest paired switches
on August 8 and 9, 2023. The first has 20 stock sales and a BIL buy. The
second sells BIL and buys 20 equities. Include mixed rotations and unchanged
days. Use a disposable PostgreSQL journal, synthetic holdings and marks,
the normal opening engine, client accounting and production guard checks.
Simulate only the broker, time and unavailable external inputs. Drive UTC,
monotonic deadlines, response timestamps, fills, posting and actual pacing
from one advancing clock. Count transport calls including all lookups.
No live connections. Replay the observed December 29 intent-to-fill delays
as a separate stress profile. These delays include submission, and the
two supervised restarts between batches are not normal per-order waits.
Distinguish assumed network, startup, processing and posting times from
measured data. Retain timing and request counts and record headroom.

Require complete account reconciliation and exact order identities on
ordinary days. Test delayed acknowledgements, partial fills, lagging
balances, stale evidence and exhaustion. Overload must stop before an
unsafe submission. An unresolved outcome is never a license to resend.
Classify a safe stop separately from an opening completed on time.

Keep synthetic cases in the regular regression set. Keep the historical
rehearsal opt-in, with SHA-256 checks on all four external inputs. Read
only local archives and emit results to the test output. Add a slower
one-second round trip profile to the original 100 ms scenarios. Do not
ship the private research archives or require them in CI.

## Posting and capacity

Only the synchronous guarded Max path may wait for an immediately preceding,
confirmed fill to post. Accept no estimate as spendable. A bounded wait can
reobserve the precise old and expected new balances and their allowed
buying power values. Keep the original unlevered check on the posted
account, reject other movements, preserve all independent position,
activity and cash checks, and stop on an unresolved lag. Charge every
additional read to the same budget. Require authority and time before
each retry. Do not change recovery or other accounts. Keep enough request
and time capacity for the terminal verification before committing a new
order. Do not extend the opening or raise the limits to pass a workload.

Reserve one extra account observation per remaining order. Read after
each new full receipt, using the actual gross rounded to cents. Preserve
the separate transactional prefix proof for the one-cent exception and
wait before that proof. Permit up to three more observations after 1, 2
and 4 seconds, subject to the original clock, authority and request cap.
Allow cash and buying power to post in either order. Only an exact old
balance may explain a lag. A return to the old balance after posting,
an unexpected cash value or invalid buying power stops the opening.
Before each new Max sale reserve the submission, one confirmation pair,
position evidence, posting observation and final sweep plus history.
Repeat the per-order reserve after the final authority check. A reserve
lost during the commit follows the existing local automation hold before
transport. Once transport starts, keep the original UNKNOWN rules.
Keep ordinary receipts durable on posting failure and report the actual
completed count. Pin the broker identity and fill of a one-cent exception
as UNKNOWN before waiting. Only the full transactional proof can promote it.

## Qualification results

The two v7 traces span July 12, 2016 through December 24, 2026. The
independent trace has 427 active openings among 2,630 simulated. The
rolling trace has 428 among 2,603, with 27 inventory boundaries. Each has
31 openings with 20 orders and eight with 21. Those counts select the
workload. The timing test replays six openings in two three-session
sequences under five timing profiles.

Both sequences start with $125,000 in synthetic cash. Use the saved
portfolio, prior close and signal, independent raw opening prices without
slippage and synthetic listing, issuer and lineage evidence. Carry the
simulated holdings and cash forward within each sequence. Compare the
side and symbol of every post-formation trade to the independent trace.
On August 8 all 20 stock positions were reduced and BIL was purchased
as the target moved from 100% to 55%. August 9 reversed that switch.

Every cell shows elapsed **seconds / requests** from 09:32 through
verification. All 30 openings reconciled, including independent checks
on identities, claims, receipts, holdings and cash.

| Opening | Immediate | Fill delays | Paced splits | Posting lag | Slow network |
| --- | ---: | ---: | ---: | ---: | ---: |
| Aug 7, 2023 formation | 115.5 / 247 | 284.5 / 331 | 437.6 / 331 | 449.3 / 369 | 470.7 / 331 |
| Aug 8, 20 sales and 1 buy | 132.6 / 282 | 327.6 / 376 | 484.1 / 376 | 485.2 / 408 | 522.3 / 368 |
| Aug 9, 1 sale and 20 buys | 123.1 / 263 | 318.1 / 357 | 474.6 / 357 | 479.4 / 395 | 507.7 / 355 |
| Apr 17, 2024 formation | 115.5 / 247 | 284.5 / 331 | 437.6 / 331 | 449.3 / 369 | 470.7 / 331 |
| Apr 18, 10 sales and 10 buys | 124.0 / 264 | 293.0 / 348 | 442.6 / 348 | 452.7 / 384 | 484.7 / 346 |
| Apr 19, no orders | 29.5 / 59 | 29.5 / 59 | 29.5 / 59 | 29.5 / 59 | 59.0 / 59 |

The first four columns use a 100 ms transport round trip. Fill delays
cycle through 20 observed PAPER intent-to-last-fill intervals (median
1.735 s, maximum 62.288 s), repeating the first for order 21. Paced
splits additionally model two fills per order and set a floor of 65.344 s
to the first intent and 10.409 s from each recorded fill to the next
intent. These floors include normal processing and reads. Posting lag
adds 3 s for cash and 5 s for power. Slow network keeps those assumptions
and uses 1 s per round trip. Longer requests can reduce the number of
polls. The least remaining time was 257.683 s. The smallest request
margin was 104 in a different run.

### Failure cases

The original path stopped on transient lag. The qualified path continued
only after fresh evidence. Permanently stale power stopped both directions
after one fill, preserving the receipt. A still-partial order remained
UNKNOWN through lookup without a second submission. A stalled final
authority check with one second left refused the local claim without a
broker call. A five-second clock skew and a start eleven minutes late
each prevented the first submission.

Repeating the longest fill delay on every order with split fills and
posting lag left eight completed purchases out of twenty. The opening
stopped at 749.416 s and 295 requests, with no ninth intent and no
unresolved order. This is an incomplete opening requiring review. A
hypothetical 20-sale, 20-buy plan exceeds even the initial request
reserve. These cases bound the qualification. Actual latency, activity
pagination, market conditions and broker behavior can differ.

### Reproduce

From `rebuild`, use the repository's disposable PostgreSQL test setup.
Run `python -m pytest -q tests/test_aegis_timing.py tests/test_aegis_posting.py`
for the synthetic cases. For the optional replay, set `AEGIS_RESEARCH`
to the local directory containing `outputs/` and `work/auto_epoch/` as
listed in `tests/qualify_aegis_openings.py`. Then run
`python -m pytest -q -s tests/qualify_aegis_openings.py`. No credentials
or broker access are required.
