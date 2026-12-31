# 5.22 · Account request capacity in a simulated opening

Use only the [offline opening checks](aegis-roth-opening-continuity.md),
a synthetic peer and disposable databases. No HTTP, credentials, scheduled
jobs, new broker access, rate-limit changes, sleeping or real clock. Never
turn a simulated result into a permission or order. Keep the installed reader
and the fixed 5.19 package unchanged.

## Asset directory

[Alpaca's stock directory](https://docs.alpaca.markets/us/docs/working-with-assets)
allows one simulated directory response per full inventory batch. Require
two fresh batches and a final clock response, keeping the same two-second
age limit through decision time. Supply an explicit, nonempty, bounded
list of at most 100,000 active US equities for each batch. Each expected asset, including
BIL, must have exactly one matching canonical UUID and symbol. Reject missing,
duplicate, ambiguous, ineligible or contradictory selected entries. Ignore
unrelated assets only after checking identities and disambiguating symbols.
Require consistent UUID and class aliases even for unrelated rows. Permit
unrelated punctuation in bounded printable, space-free ASCII symbols, but
reject ambiguous names even if their letter case differs. Include BIL in
the read universe from the verified model even when it has no order. Do
not discard unexpected positions when narrowing to the plan for dispatch.
Disallow a mixture of individual and bulk replies or a missing directory.
Require strictly positive directory latency and disjoint observations.
Keep each directory response's request and receipt time on every selected row.
A cached directory, a missing page or a new budget for decoding is unacceptable.
Retain the original acquisition interface to check the expanded read, account
identity, history, account changes and time. Never infer funding or eligibility
to reuse proceeds from the directory.

## Request pacing

[Alpaca's documented limit](https://alpaca.markets/support/usage-limit-api-calls)
is 200 calls per minute per account. Model a conservative 150 calls per
rolling minute for the exercise. Reserve 50 for independent activity. This
is a test assumption. A real implementation must share an account budget
with all callers and handle throttling. Each batch counts an account read,
configuration, positions, open orders, every activity page and either one
directory or each expected asset. Count the final clock, lookups and every
order request separately. A single-page bulk check costs 13 requests.
For 41 assets, individual reads would cost 93 for the same check.

Reserve an entire group before it starts, including the worst planned
number of pages and other calls. Keep reservations through a full 60 seconds
after the last possible request in the group. Do not recycle an unused
reservation. Model only serial groups. If waiting is needed, move the
whole group later and acquire fresh evidence after the wait. Never extend
the freshness of a read or assume the clock stops while waiting. Require the
entire reservation to fit strictly before the end of the eligible window.
Bind a bulk read reservation to both raw batches, each page cap and the
planned time interval before expansion. Require the complete opening
schedule to fit, including both stages of a rotation, before the first
simulated claim. Reject impossible batches, reversed time, claimed future
credit and late work. Leave the first minute of the window unused to age out possible
earlier activity, without a reset between orders. Reconciliation of a
possibly submitted order remains necessary outside the placement window.

## Qualification

Price a synthetic January 4 formation from the preceding verified model and
independently supplied test cash, taking no credit for missing evidence.
Drive the simulated dispatcher with full paired bulk reads, a broker clock,
order observations and rolling account changes. Bind actual synthetic fill
identities and amounts to the resulting inventory. Count request consumption,
check holds for stale or inconsistent reads, prove that pacing precedes
fresh reads, and restore in an empty fenced database. Also measure worst-case
rotations under both directory approaches. Test burst boundaries, overlapping
activity pages, slow replies and a missed cutoff. A passing modeled opening
does not establish real latency, rate capacity, settled cash or LIVE permission.
