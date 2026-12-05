# PAPER reconciliation of an executed fee with an omitted amount

Owner decision, 2026-12-05, before implementation. This replaces the recently
selected missing-amount activation and green-wait approach in PRs 676–678. The
owner requests reversal of that approach to the extent installed, followed by
a narrowly bounded account reconciliation fallback. Deliver and qualify the
replacement before changing the installed PAPER release. Preserve the canonical
book, command journal, signed receipts, backups and all historical source
inventories. Unmerged PR 678 is superseded and must not be installed.

## Evidence and meaning

Alpaca returned an executed USD `FEE / CAT` for business date 2026-12-04 and
settlement date 2026-12-07 without a `net_amount` field. Its details contain no
amount. Twenty-five earlier fees, including sixteen one-cent CAT fees, have
explicit amounts and are recorded in the owned account ledger. Read-only
reconciliation found $2,801.20 explained by the saved plan, durable fills and
complete cash records, versus stable broker cash of $2,801.19. Two December 4
executions total 10.672374157 shares; the published CAT calculation rounds to
one cent. These observations support a bounded inference; they do not establish
that an optional API field means a default amount or that a correction will
ever arrive. The provider itself marks the event executed, not amount-pending.

The new rule is an explicit owner-selected PAPER accounting policy. It does
not assert new Alpaca guarantees, source finality, verified historical returns,
or LIVE authority. Wealth Core and Sentinel remain independent of broker
state. Execution alone observes and reconciles the broker account.

## Qualification boundary

The fallback applies only to the selected, owned Alpaca PAPER account and an
otherwise valid, completed, USD `FEE` event whose original object entirely
omits `net_amount`. Explicit null, blank, malformed, positive or zero amounts
never enter this fallback; explicit amounts retain their existing validation
and accounting. Other missing cash amounts retain their existing refusal.

Require exactly one unresolved omitted-amount fee in the complete accepted
account observation. Preserve its native reference, event identity, subtype,
business/settlement dates and original decoded payload. All other published cash events
must be complete and consistent with the retained cursor and ledger. Ordinary
fill, amendment, transfer, custody and account-identity checks remain mandatory.
No pending credit, unconfirmed fill cash, working order, UNKNOWN command outcome
or unrelated reconciliation fault may be explained by this fee.
The typed pending evidence also retains every native trade publication in the
accepted batch. Each trade newer than the previously accepted cash event cursor
must match an active owned native fill, its exact quantity/price/time, durable
command asset and side, and signed posted cash. An unowned completed round trip
must not disappear behind unchanged current holdings and become a fee inference.
Retain the trade-evidence commitment in the inferred proof.

Use the existing immutable account-plan cash baseline and exact durable fill
equation, plus all other complete native cash activity. Require fresh stable
same-account cash and clean holdings/orders reconciliation under the existing
owned writer and account guards. The only accepted unexplained balance change
is an exact debit of USD 0.01 or USD 0.02. Zero, credits, fractional-cent values,
larger differences, ambiguous baselines, multiple missing fees or other
incomplete evidence refuse. This is not a general cash-discrepancy tolerance.
The bound is attached to the one native fee identity; retries and restarts
cannot consume it again or create repeated allowances for the same event.
The total inferred fee debit per account and fee business day is also capped
at two cents, so successive observations cannot turn the allowance into a
series of separately permitted discrepancies.

## Durable accounting and replay

Retain an explicitly typed inferred-fee reconciliation record in the existing
namespaced execution evidence store. It binds the original amount-less event,
account and deployment, immutable baseline, exact fill/cash evidence, fresh
observed cash, inferred debit and policy version. Keep the original broker
payload unchanged. The record must identify the amount as inferred from account
reconciliation; never fabricate a broker-published `net_amount`.

The inferred expense is internal account cash, using the existing fee/cash
ledger rather than another book or an external capital flow. Persist its proof,
single fee expense, event membership and accepted cursor in one transaction.
A refusal or unknown transaction result cannot publish a partial batch. Restore
and replay must validate the same proof and preserve its identity. Re-observing
the same omitted event reuses its original inferred debit rather than computing
another adjustment from a newer balance.

If an explicit native amount later appears and equals the recorded inference,
retain confirmation evidence without another cash charge. A different amount,
changed account/date/classification or contradictory replay must enter explicit
correction/recovery; never silently overwrite the inferred expense, relabel an
UNKNOWN outcome as failed, or count the native fee a second time. Existing
explicit correction/bust identities keep their ordinary recovery contract.

## Activation, display and rollback

Implementation uses a typed omitted-fee exception carrying the complete accepted
cash batch and untouched omitted events. Ordinary callers continue to refuse.
PAPER preparation and recovery may first earn the existing settled-account
reconciliation bracket outside cash ingestion's savepoint, then pass a typed
cash basis into a second ingestion. The basis reuses `_plan_fill_cash`, the
validated original plan cash baseline and a durable clean observation receipt.
A final read-only account/book check inside ingestion must agree with that
bracket, be no more than thirty seconds old, and find no intervening work.
Reconciliation itself must never commit inside the ingestion savepoint.

The existing processed-session namespace stores one immutable, validated JSON
proof per account/native fee reference. Its content hash is included explicitly
in the normal internal-FEE cash-flow detail and therefore in cash membership.
Every ledger restore validates the referenced proof and its immutable plan and
baseline hashes; every retained proof must have its exact fee row. Matching
published confirmations retain separate immutable evidence and keep the original
inference identity. No schema migration or alternate accounting store is needed.
While any inferred fee is retained, cash reads use the existing complete native
replay rather than retaining only the event-cursor suffix. Revalidate every
inferred native reference, including an explicit amount added to the original
record. An omitted inferred reference refuses. This reuses the same bounded
activity read and its existing resource limits; it does not add a poller or
claim vendor finality.
Legacy cash classification/stock-leg replay validates the original ledger
before fetching and staging new inference evidence. Its retained-coverage check
uses that verified pre-ingestion snapshot. Restore validation stays strict: a
durable inferred proof without its exact cash expense remains corruption.

Restore the ordinary fenced activation and scheduler contracts replaced by the
missing-amount green-wait changes. Preparation must earn current cash, plan,
reconciliation, source and authority checks before activation. A qualified
inferred fee may satisfy its one accounting gap; it supplies no target, order,
funding, leverage or liquidation exemption. Preserve long-only/unlevered and
fresh actual-cash guards at every broker operation. Leave the older documented
known-fee/account-balance propagation handling intact.

Withdraw the new planless missing-amount activation handoff and special healthy
dashboard classification from PRs 676–677; PR 678's unmerged display/callback
extension is not part of this replacement. Preserve already issued receipts,
original retry windows and immutable history. Do not downgrade or rewrite the
running database to undo those releases. Keep all predecessor source witnesses
and seal the replacement against the exact installed release.

Show the inferred fee and its reconciliation basis as an explicit account fact.
Green follows ordinary independently healthy preparation and the existing
exact-view operator acknowledgment. It does not mean Alpaca supplied the absent
field. Unqualified cash gaps and unrelated failures remain visible and blocking.

The code rollback restores the pre-676 activation, scheduler, display and
cash-wait mount behavior. Retain the later source-inventory witnesses and their
historical test fixtures rather than rolling those records backward. Keep the
superseded design document as a dated record with this replacement clearly
identified. Already issued runtime certificates and receipts are not edited.

Qualify positive one- and two-cent cases, all negative boundaries, exact omitted
versus explicit field semantics, source/account/fill/order races, replay,
confirmation/conflict and atomic rollback/restore. Execute guard-removal
falsifiers. Run a local patch qualification before PR delivery, required CI
before merge, and the canonical backed PAPER install/activation/acknowledgment
path. Verify the real account and UI after installation; preserve book, journal,
backups, LIVE prohibition and the protected backtest.

Local qualification on December 5 used fresh authenticated Alpaca observations,
the production permanent-identity resolver and bounded recovery action reader,
and the canonical read-only PAPER preparation wrapper. A private database held
497,539 bytes of copied execution evidence; the canonical database connection
remained repeatable-read/read-only and the wrapper prohibited broker mutations.
The actual absent-field CAT event reconciled an exact one-cent expense against
$2,801.20 explained cash and $2,801.19 observed cash. Its original payload,
single expense, durable proof/membership and idempotent replay were verified;
the private database was removed. The bounded probe peaked at 633,716,736 bytes
inside a 768 MiB limit while preserving the normal 1 GiB host reserve.

Targeted final accounting, replay, source-history, dashboard and installer tests
passed 293 checks. Three credential falsifiers require root; they separately
passed in an isolated test container with only their required file/uid/process
capabilities. Earlier lifecycle regression coverage passed 558 checks. Required
repository CI and the actual backed installation/activation remain delivery
gates; this local result is not a production activation or acknowledgment.
