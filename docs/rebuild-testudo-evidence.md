# Independent Testudo market evidence

Use a dedicated `testudo_evidence` schema in the isolated shadow
PostgreSQL database. The writer imports complete dated observations from
a separate read-only collector connection. It never reads a broker,
consults a trading plan, changes a strategy checkpoint or requires a
successful strategy close. A later day can be retained before an earlier
gap is resolved. Journal order and approval rules still govern replay.

Initialize the schema with `testudo_evidence.initialize(db)`. Call
`append(db, collector, captures, day, receipt_sha256=...)` with an
independently observed receipt digest. For each date, verify the exact
RC1 receipt and all inputs in one repeatable-read snapshot. Preserve the
receipt bytes, complete catalog including excluded and unresolved entries,
native asset IDs, ticker, exchange, continuity and observation dates,
OpenFIGI identities and decisions, raw and signal quotes, SPY marks and
every captured action group. Preserve exact decimal action terms. Registry
supplements and strategy state remain separate from provider observations.

Keep an immutable row per exchange date. The row stores a versioned digest
over the uncompressed observation. PostgreSQL rejects updates, deletes and
truncation. An identical retry checks the existing row and succeeds.
Changed inputs conflict without replacing the first record. Keep original
capture files under their existing retention policy. Include this schema
in recovery exports when installed.

A recovered observation additionally requires `predecessor` and
`approval_sha256` matching the owner's post-recovery review for this
session, catalog and receipt. Store both alongside the original receipt
version and actual timestamp. Never promote a later observation to a
same-day one. Ordinary scheduled ingestion cannot supply these approvals.

`sessions(db)` lists session and receipt digests for scheduling.
`read(db, day, expected=...)` returns a checked observation, optionally
bound to an independent record pin. Reconstitute the exact typed catalog,
prices and action capture and recompute the receipt, catalog, price and
action digests even if the files and original collector are unavailable.
Keep the normal strategy guards and require that the stored predecessor
matches the actual journal before using any recovered input.

Require the collector's exclusive offline guard and refuse a source with
any publication or opening rehearsal. Expand the complete dated catalog
once on import and apply the same catalog and input verification on both
paths. Each quote must contain one bar or a recorded absence for that day,
with matching raw and adjusted opens. The bill bar is mandatory.
