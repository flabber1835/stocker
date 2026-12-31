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

## 5.28 · Delayed fills and reconnection in the offline rehearsal

The original simulated order group reserves one status poll. Make the
positive integer poll count explicit, defaulting to one. Before any
simulated claim reserve the lookup, paired inventory, send and **all**
planned polls for each leg. The full group, including the waits, must fit
its configured duration. Use the same read-only reservations for claim
and confirmation as before. A longer reservation never changes the
two-second evidence age or exchange cutoff. Unused poll calls cannot
be borrowed by the next order. Do not begin selling if the planned
replacement stage would miss the cutoff.

Model a restart within the placement window explicitly. A new simulated
pacer supplied a restart timestamp treats the preceding minute as fully
used at that timestamp. Reject new work before restart. Reserve the first
new group no earlier than a minute after restart, even late in the opening.
Require a UTC timestamp inside the original opening. The normal initial
pacer retains its existing opening anchor. This is a capacity assumption
for a single, isolated test peer. It cannot establish an account-wide
live rate budget or prohibit later reconciliation.

An accepted order can have a null fill time. Preserve it as pending on
lookup. In the complete simulated formation, exercise repeated pending
polls before the final fill and verify the same order identity, correct
quantities, cash and call totals. A dropped acknowledgment after the peer
accepts an order remains UNKNOWN and holds the account. Reconnect to the
original disposable database, reconcile only by identity and keep the
stop. Prove the unknown and later observed states separately by cold
restore. Reject an obsolete checkpoint and prevent command execution on
a fenced restore. No new order, automatic hold release or restart of the
same trade. These tests use only simulated fills and in-memory recovery
stores. They grant no access to a broker or deployed instance.

## 5.30 · Last safe time to start a simulated sale

A direct call to the disarmed stepped dispatcher could start a sale one
second before the opening ended even when the full rotation schedule was
impossible. Add a mandatory time veto to this path. Keep broker access,
the live hold, the two-second freshness rule and all existing funding,
posting and permission checks unchanged.

Use the same serial reservation math as the offline scheduler. For this
exercise budget two activity pages per batch, a fresh bulk directory,
four fill polls per order and seven seconds per group. Treat the preceding
minute as fully occupied when estimating the time needed from any check.
These are explicit simulation assumptions. This calculation can veto a
sale but cannot reserve actual capacity, predict a fill, or make a slower
caller’s plan safe. A real account still requires a shared durable rate
budget and a schedule based on its actual work.

Before claiming a rotation, count both claims, every sale and replacement,
and both inventory confirmations. Before attempting each remaining sale,
count just the unfilled sale suffix, sale confirmation and full replacement
stage. Derive that suffix from the verified journal. Compute an exclusive
cutoff by subtracting the corresponding schedule duration from the end
of the opening. The duration is translation invariant because each run
starts with a full quiet minute and uses only relative reservations.
Equal time is too late. The earlier of this cutoff and any caller-supplied
deadline applies. Recheck at the delivery marker, after its commit, and at
the simulated handoff after encoding.

If capacity runs out, persist a hold. Keep the original possible-delivery
marker on any interruption after its commit. A hold must never suppress
lookups of previously attempted orders, force a repeat send, authorize
sales or generate a compensating order. Pure sales, formation, purchases
after confirmed sales and idle sessions keep their existing behavior.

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
