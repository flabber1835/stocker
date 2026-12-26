# Exporting the Testudo research journal

Run this step under the isolated Testudo writer lock after collection, even
when the last close is stale. The caller supplies a validated rolling history,
listing map, historical action boundary and a checkpoint describing only the
origin, tip and close. For this daily shadow journal the backup identity
is the origin key returned by `testudo_daily.initialize`. The checkpoint
contains exactly `identity`, `tip` and `close` (ISO exchange date).
Preserve the exact JSON bytes. Keep provider settings,
broker observations, grants, authorizations and credentials out of this
interface. Only the dedicated local socket databases are eligible.

Check the journal chain against the supplied origin and checkpoint. Export
only the daily shadow schema with its table definitions. Refuse a simulator
journal containing `cycles`. Export just the collector's
two FIGI tables with their definitions. Each custom PostgreSQL dump uses a
read-only transaction's exported snapshot and excludes permissions, comments
and large objects. The caller must exclude other shadow writers. The
collector can add data independently. Reject a changed capture inventory
during export and recheck it before sealing the handoff.

Accept only private single-link provider batches and dated receipts, skipping
runtime locks. Check the due receipt against the retained catalog and market
data offline. Permit an absent receipt, retaining all earlier files and
flagging the missing collection. Reject an invalid receipt. Recompute the
complete catalog digest of every older receipt in the same repeatable-read
snapshot used by the collector dump. This covers exclusions as well as held
names. A missing dated catalog or changed decision prevents publication
and rotation even if today's receipt is intact. Preserve the original
pricing decisions and recheck all receipts against the restored data. Verify
the original gzip checksums, reserve space for both dumps and recheck the
file inventory before publishing. The two gzip streams each contain a JSON object
mapping a relative name to its base64 bytes. Stream large batches in
bounded chunks and hash the bytes read instead of buffering a second
complete copy in memory. `receipts.json.gz` contains
`daily/YYYY-MM-DD.json` entries. `market.json.gz` contains the original
price and action batch names. Preserve the original 32-byte batch prefixes.
The action boundary carries its session and either the recorded action
groups or a digest referring to the corresponding retained daily receipt.
The producer validates the full history and links before export. The driver
checks their serialized shape without constructing a second large history.

Each new scheduled backup also seals `recovery.json`. It contains the
approved journal origin, reconstructed candidate digest, import session,
exact producing Testudo release revision and an explicit reconstruction
label. Recheck the first journal session and the candidate-bound rolling
digest against the same journal used for export. No caller-controlled
extra fields or raw configuration are copied. Keep the manifest pin
independently. A legacy export without recovery data can still be read and
verified. It cannot qualify for blank-host continuation. Repeated backups
of an already completed day continue to reuse that generation.

Include a sealed `capture-index.json` mapping each receipt and provider
batch filename to its SHA-256. Check that every previously retained entry
still appears with the same content before staging a replacement and before
rotating older generations. Every new native observation extends that index.
Missing or revised observations need review. Never discard an earlier
generation to make a failing replacement fit. The host also pins the
independently verified Windows backing drive for storage checks on WSL.

Publish only a complete, private export in an unused destination. Pass its
manifest hash to the [local backup and health checks](rebuild-testudo-operations.md).
Keep that pin independently. Reuse the sealed export for retries because
new PostgreSQL dumps include new timestamps. Publish a changed same-day
export only after receipt or journal progress.

For a blank-host drill use the independently pinned generation and matching
Testudo software with two new empty, isolated PostgreSQL 16 databases and
a new private directory. Restore `research.dump`, initialize the offline
planning schemas and load the two collector tables there. Refuse a
nonempty database. Recreate only indexed capture files. Require the exact
rolling state, pinned candidate, original seed session, journal chain and
all dated receipts to verify before publishing the new identity and
capture directories. Discard incomplete scratch databases after any error.
No schedule, trading authority or account binding travels with this export.
