# Verified issuer evidence for RC1 PAPER purchases

The [trading-day contract](rebuild-trading-day.md) keeps a separate shadow
portfolio. The [legacy account policy](paper-issuer-admission.md) restricts
new purchases by operating company. Preserve both. Keep each strategy
security ID, its position history, ranking and exposure decision unchanged.
Use company evidence only in execution. An unresolved company prevents an
affected purchase and cannot authorize a forced sale.

## Evidence and identity

The execution caller binds an asset UUID, original symbol, exchange and
eligible OpenFIGI decision from the same current inventory record to each
candidate and incumbent. The public SEC file has no broker UUID. It cannot
establish that a given inventory entry belongs to that broker position.
The caller must check that binding separately before resolving a company.

Use the SEC [listed ticker and exchange file](https://www.sec.gov/files/company_tickers_exchange.json).
Require a unique matching exchange and ticker and a nonzero ten-digit
CIK. Preserve bounded printable SEC ticker spellings, including instruments
the broker does not support. Only valid broker symbols can resolve. Only
a final single-letter class separator can translate between a dot and
hyphen. Never infer a relationship
from a name, a ticker prefix or OpenFIGI identifiers. Support common stock,
REIT, MLP and limited partnership classifications from the legacy policy.
Fund registrants cannot stand in for operating companies.

For depositary receipts require separate [reviewed filing
evidence](rebuild-issuer-filings.md) of the underlying operating issuer,
the applicable share classes and venue. All admitted classes of a single
issuer reserve one company. A directory match alone cannot qualify a
receipt. Unreviewed or unsupported listings remain unresolved.

## Refresh and storage

Refresh outside order submission, with no broker client or credentials.
Use the configured private SEC contact for the declared user agent. Never
store the contact in a snapshot or error. Allow up to two fixed HTTPS GETs,
four seconds per request with a two MiB response limit, without redirects,
proxy inheritance or automatic retries. Failure to retrieve valid directory
evidence cannot renew its age. If a configured filing cannot be confirmed,
publish the fresh directory with a partial maintenance status. Alert the
operator, block the affected issuer, and permit retry after one hour.
Unrelated verified companies remain usable.

Persist a versioned snapshot together with its independently checked
SHA-256. Include the source URLs, response hashes, actual UTC request start,
original SEC associations and a bounded first-observation catalog. Each
successful refresh must read the preceding catalog even when expired.
Remember identities across ticker disappearances. Quarantine conflicting
CIKs and ambiguous spellings, including during subsequent refreshes.
Never resolve a disappeared ticker from the catalog alone. Serialize
updates in the persistence layer. Loss or corruption of existing evidence
requires review and cannot be handled as a fresh installation.

Use one UTC clock reading per decision. The evidence must already have
been observed and be less than 30 days old. Never extend validity on a
cache hit or retry. This is current evidence only. No historical eligibility
or simulated purchase is inferred from it.

## Private host cache

Store only the contact assignment `SENTINEL_SEC_CONTACT_EMAIL` in the
owner's private `STATE/issuer.env`, mode 0600. Keep the directory at 0700.
Both host launchers use their checked RC1 state directory. The separate
market and trading bindings do not participate. No contact file means
no scheduled SEC reads. The purchase check still requires valid evidence.

Use the existing isolated interpreter and the revision, state directory
and settings pin shown in the installed inventory unit. Initialize only
when provisioning a new reference. The second command is also available
for maintenance outside the regular opening window.

```sh
"$RELEASE/.venv/bin/python" -IB "$RELEASE/rebuild/deploy/shadow_host.py" issuer-init "$REVISION" "$STATE" "$PIN"
"$RELEASE/.venv/bin/python" -IB "$RELEASE/rebuild/deploy/shadow_host.py" issuer-refresh "$REVISION" "$STATE" "$PIN"
```

After successful midday inventory the existing supervisor can launch
the refresh in a separate process with an empty environment and a
15-second timeout. No provider request runs inside PAPER order handling.
Inventory completion and evening jobs do not depend on this update.
On failure, report a generic maintenance alert. Do not log responses,
settings or exception text. Keep a 1-hour minimum between attempted
updates and skip fully successful refreshes for the rest of the New York day.
Remember each attempt before network access on an existing installation.

An incomplete refresh, a failed attempt or a timed-out inventory child
leaves a private, empty `STATE/issuer-warning` marker with mode 0600.
Check this marker and the generic journal alert after inventory. The next
dashboard publication or watch displays a fixed maintenance warning while
the marker exists. A banner change alone does not indicate a stale close.
Keep the warning through skipped jobs, deferred retries and unrelated
successes. Clear it only after a complete issuer update or verification of
a complete, current New York day cache. A partial cache remains flagged.

Keep the marker outside the transaction journal, capture tree and backups.
Never include settings, contact details, response data or exception text.
The marker grants no trading authority and has no effect on inventory,
collection or the separate operator-managed `RC1-ATTENTION` alert.
If marker storage fails, report that failure in the local journal.

A nonblocking exclusive lock on the private state directory serializes
writers. Atomically publish the digest-checked payload and retry timestamp
in one 0600 regular file at `STATE/issuer-reference.json`. Reject linked
files, aliases and invalid permissions. Readers never fetch data and
refuse evidence past its original expiry. A missing, expired or corrupt
cache cannot authorize a purchase. The maintenance command may use an
expired snapshot only to preserve identity history on a fresh observation.
Scheduled retries must never recreate a missing file. A failed first
initialization requires a new explicit attempt.

This public-data cache is independent of the transaction journal and local
backups. On a replacement host, review prior conflicting identities before
initializing evidence and independently qualify the new issuer bindings.
