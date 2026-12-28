# Aegis Max

## Interpreting the controller

The warning state combines a persistent peer trigger and the separate rates
test. The affected count alone cannot indicate their combined state. The
controller can choose intermediate weights. Its five-percentage-point
deadband applies after calculation of the desired risk target. A prior 58%
weight can therefore persist when the desired value is 55%, provided the
underlying strategy permits it. An outstanding band rebalance at the first
positive allocation requires review. Never force the trade by ignoring it.

The historical reference assumes a constant sleeve weight between target
changes, with 10 basis points per unit of capital switched at target changes.
Broker quantities drift. Compare observed weights and actual costs separately
from the frozen reference without feeding realized outcomes to the strategy.
For the reviewed 2016–2026 K60 books, an offline sensitivity carrying the two
sleeves between switches and recalculating the original risk rule changed
11 daily targets. CAGR moved from 18.4646% to 18.4126% and maximum drawdown
from −18.5499% to −18.4784%. This is a model sensitivity only.

Aegis Max is the research name for Aegis Plus K60. Historical Aegis Plus
(qg) remains separate. This is a non-trading controller on the isolated
Testudo installation. It has no broker interface, no account input, no
execution plan and no permission to modify the Testudo collector, planning
journal, original Sentinel decision, scheduled work or existing account.
Do not round an intermediate exposure into a Sentinel order.

## Version 1

Start with the reviewed Testudo v7 market epoch of 2016-01-04. The first
portfolio close is 2016-07-11 after 130 warm-up sessions. Use the frozen
$50,000, 20-slot Testudo book, 7.5% drift band and selective shared stops.
Recompute original Sentinel on its own observations, then the research
Aurora recovery path. During recovery, eight positive leadership closes
and three healthy closes can signal partial exposure after stress clears
or slow stress has aged 20 closes with three good closes. Require a
positive 20-close portfolio return bounded by both SPY and leadership.
A pending signal takes effect on the following decision. A new stress
episode cancels an active or pending exception through the current recovery.

Launch a helper on the first XNYS session of each month from August 2016.
After 60 prior closes, the newest 60 eligible books have one vote each.
Include every still-warming book in the inputs. Do not replace a missing
voter with an older book. Sum five arithmetic opening returns relative to
the previous close. A sum strictly below −2% is affected. Require at least
five votes and two thirds affected. Renew the warning for 20 closes
including the trigger only if the frozen SPY total return index is strictly
less than 10% below its trailing 252-close high. A dated rate warning can
independently activate protection for the current close.

Carry yesterday's exposure overnight. Apply the decision at the next open
with 10 basis points per unit switched. BIL supplies the defensive factors.
The controller tracks its own modeled value and high independently of
broker assets. Use the frozen 20-return volatility estimate and 42-session
risk horizon. During warnings cap exposure at 55% and apply the risk
limit from 15% drawdown. Otherwise start at 20% and retain the 55% floor
on the risk limit below 25% drawdown. Changes smaller than five percentage
points retain the prior target subject to Aurora. Keep the research
floating-point arithmetic. No value here is a broker quantity.

## Replay and installation

Use the reviewed release Testudo-v7-reviewed-20261224, checked against
its exact ZIP digest. Recompute decisions from portfolio marks and the
dated policy calendar. The expected daily account series and warnings
are checks only. Reject a failed comparison. Keep the strategy in a
separate private, revision-specific research directory on the Testudo
host. Verify the installed sources and replay on the host before selecting
this research package. Keep the original collector and shadow release
intact. Roll back by deselecting this package alone.

Run the isolated Python environment with -IB and rebuild/deploy/aegis_max.py
followed by the snapshot path. The command produces a research receipt.
To continue, supply an optional JSON-lines file of consecutive, complete
close inputs after the frozen boundary. Supply its SHA-256 independently
with --sha256. Replay from the immutable boundary on every invocation.
Append only approved observations and retain the input file separately.
The first record must follow 2026-12-24 on XNYS. Use the Close schema in
stocker_batch.aegis_max. Include the main Testudo marks, the exact active
and warming monthly books keyed by launch date, SPY index in the same
units and the as-of rates flag. BIL gap and safe are multiplicative factors.
The SPY index uses the raw closes plus cash distributions convention.
Do not infer missing daily books, rate flags or future marks from the
original single-book collector. The output carries the last observed
date and is never a current trading instruction. No automatic ingestion
or PAPER trading is enabled by this installation.

Keep the full development and review history on the testudo branch.
The installation must not repurpose earlier 2016 qualification receipts,
or represent reconstructed eligibility or modeled cash timing as
historical broker records.
