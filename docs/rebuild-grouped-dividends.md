# Multiple cash dividends during historical RC1 formation

This extends the [single-payment checks](rebuild-formation.md) only for
retrospective shadow formation. Use the whole set of cash distributions
for one verified asset and ex-date. Never select a subset, merge rows
to mask a bad component, infer a net payment or credit a broker account.
Single dividends retain their original validation paths.

## Terms and price evidence

Require the same ticker, independently matched asset and checksum-valid
CUSIP on every component. Require a unique nonzero provider UUID and
distinct economic terms (per-share rate and payable date) for each
component. A metadata or flag difference alone cannot justify a second
entitlement. Every rate must be finite and strictly positive. Bound
grouped rates to the existing dividend precision of 24 integer places
and 21 fractional places before converting to an exact fraction. Every
component requires explicit ordinary or special and domestic or foreign
flags, an exact ex-date, a matching effective date if supplied and a
payable date on or after the ex-date. A declaration cannot follow the
ex-date. If supplied, a record date must be between ex-date and payment.
A special dividend also requires the ex-date as its record date.
Refuse subtype, due-bill, non-USD and simultaneous structural action
terms. Missing currency is acceptable only under the price test below.

Use the unchanged price and volume tests for the preceding close and
the ex-date. Rounded prices on one day can span more than one cent of
possible distributions. For a group only, intersect the pre-event
scale bounds from up to five consecutive exchange sessions ending on
the preceding close. Use the existing price response starting at the
first decision close. Remain inside the verified listing interval.
Do not cross any intervening dividend, split or other history boundary.
Require every bar within this window and reject contradictory factors.
Do not search for a convenient subset of bars or inspect later sessions.

The preceding session's raw close remains the sole denominator. Confirm
the exact gross sum against the adjustment interval using rational
arithmetic, even for domestic ordinary payments. Retain the strict
one-cent uncertainty limit on both sides. Require the interval to exclude
the total less the smallest payment. Because all rates are positive,
this rules out every proper subset of the observed payments.
Stop if any identity, terms, prices or totals remain in doubt.

Keep the existing foreign and domestic special receipts byte-for-byte.
When both apply to a group require both price witnesses to agree
and to pass independently at their own reported precision.
Acquire a separate `group-proof` for multiple domestic ordinary payments
that have neither witness. Keep it within the primary acquisition.
Earlier sealed captures lacking that evidence remain unchanged and
cannot authorize such a group. Never repair a sealed receipt in place.

## Settlement and reporting

Pass the verified components in deterministic source order to V3. Keep
each original amount and source ID on its own claim. Use the existing
prior-close entitlement and one-session shadow settlement delay. Count
the original foreign and special flags once per component. A foreign
special dividend counts in both categories and earns one entitlement.
No account statement, PAPER execution or daily review rule changes here.
