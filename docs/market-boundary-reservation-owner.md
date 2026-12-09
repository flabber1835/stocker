# One reader for market boundary reservations

The verifier's opening reservation checked the cycle against the bound account
and the lease against the control generation. It did not compare the cycle's
certificate or configuration with current control, or current control with
the bound account. A replaced control identity could therefore leave enough
old evidence to postpone an optional scan. The closing verifier used stricter
native facts. SHADOW retention also reconstructed the current cycle/account
binding to decide whether a closing plan could still use the corpus.

Use one broker-free, read-only boundary reader for these scheduling facts. The
cycle, account binding, current control, lease, and registered publication job
remain authoritative. The verifier owns application of typed reservation
results to optional refresh admission, with its existing exact-subject and
original receipt expiry rules. Its open reservation requires the same exact
approved control/account/certificate/configuration as a current close and
ends at the earlier of the existing opening cutoff and the sampled lease
expiry. Active closing callbacks still use the existing exact cycle/instance
and fence checks. Retain the settled prior-generation exception and match its
two release bindings. A closing source-job wait retains the existing signed
request identity, registration, bounds and uniqueness checks inside the
verifier's short read-only snapshot.

SHADOW retention consumes the shared native cycle/account and current-control
facts with a different policy. It must protect potentially ongoing preparation
before a live callback or approved lease has appeared. Keep that broader
predicate, its own database clock and its separate calendar opening exclusion.
Neither a verifier scheduling refusal nor a missing callback supplies a
retention safety clearance. Retention still owns its existing authorization,
pin, and delete transaction.

No new lease, cross-transaction permission, migration, or work enqueue is
needed. Neither owner treats a reservation as readiness or trading authority.
A stale or ambiguous verifier witness lets ordinary verification run. The
backup worker retains its distinct calendar, broad resource-overlap and
durability policy. The new module and exact read-only successors require the
existing operational release qualification. Retain historical source pins
and the protected economic contribution unchanged.

Qualify open mismatched binding, certificate, configuration, expired lease
and short lease cutoff, then close registered publisher and callback handoff
including replacement, ambiguity and the existing early-close boundary.
Qualify real PostgreSQL visibility across ownership changes and verify that
retention still protects an eligible closing cycle without a live callback.
