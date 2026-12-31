# Release 5.10 — held Roth first-opening rehearsal

This on-demand check combines the [verified market projection and account
observation](aegis-roth-observation.md) with the parts of the
[opening safeguards](aegis-roth-safeguards.md) that can be tested on an
empty first-opening account. It cannot submit, cancel, approve, reserve,
transfer or journal an order. It never creates a broker binding or a
capital mandate. Leave trading disabled, the emergency hold in force,
and the daily market, recovery and monitoring services unchanged.

## Evidence boundary

The caller must check the current boot, running engine, service hold,
selected generation and matching verified publication before and after
the process. Use the offline 5.6 Shared replay with no account data.
Include the verified selection source in the in-memory projection.
Only an independent close can satisfy that requirement. Allow a current,
verified seed or archive replay to illustrate allocations, always flagging
the missing independent close. Refuse a stale or future close, an invalid
projection, or an unknown source before any account request. Discard
results if the selection or hold changes during the run.

Use the separate limited execution reader with the same fixed 5.6 HTTPS
GET allowlist, identity check, request limits and no retries. Require the
independently supplied account number and a valid account UUID before
any other read. A contradicted or ambiguous account type, or a change
between snapshots, invalidates identity for the separate session reader.
Compare the entire account and configuration again after
matching the symbol, asset UUID, activity, tradability and fractional
eligibility of the proposed universe including BIL. Require empty positions
and open orders on both reads. Refuse pending amounts, restrictions,
inconsistent account value, or a cash versus buying-power difference of
more than one dollar. An omitted fee or transfer field remains unknown.
Only matching complete account, configuration, positions and open-order
snapshots establish identity for recurring reads. If inventory is already
nonempty, recheck it without looking up target assets. A stable identity
may still be observed with the opening blocked. A changed or incomplete
second pass cannot qualify enrollment. No new account details are exported.

## Illustration and unresolved checks

Use the lesser of observed cash and buying power at 1×, rounded down to
cents. Use the existing Max first-opening allocator at verified closing
marks, including its original entry priority, Core cash, BIL sleeve and
rounding reserve. Share the 5.7 session boundaries, typed line limits,
exposure ceilings and group funding checks as pure functions. In this
reader the ceiling is illustrative capacity and the two account balances
are the observed values, including fractions of a cent. Keep the 5.7
installation unchanged. The complete simulation remains separate.
Deduct the existing dollar of headroom per funded leg. Reject clipped,
omitted, under-minimum or overallocated groups in full. There are no
sales or proceeds in this rehearsal.

Show the host's position relative to the XNYS opening window from two
minutes after the regular open through, but excluding, fifteen minutes
after it. This cannot establish that the market is open. No broker clock
or live quote endpoint is added. Always report those missing checks,
settlement, independent reconciliation and exclusive control, the absent
live mandate and the emergency hold. Report additional blockers for
unconfirmed subtype, incomplete obligations, non-independent market data,
an unavailable or out-of-window host time and failed observations.
Never construct a complete 5.7 plan or evidence record from assumptions
about those fields. An illustration can succeed while execution is held.

Only the private local operator review may receive the illustrative
symbols, instrument UUIDs and exact two-decimal principal amounts. Return
no account UUID, account number, raw broker response, portfolio balances,
diagnostic text, client order identifier or credentials. Do not publish
these legs to the dashboard, NAS, console logs or notifications. A blocked
observation returns no legs. Use synthetic transport and model fixtures
for CI, including clock transitions, inconsistent snapshots and incomplete
funding. No test opens a real broker connection.
