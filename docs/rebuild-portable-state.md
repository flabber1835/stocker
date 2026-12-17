# Portable database state for local RC1 recovery

The [trading day](rebuild-trading-day.md) keeps the simulated journal and
the separate PAPER journal apart. Both formats cover the private
PostgreSQL 16 installation created by `deploy/provision.py`.
A restored copy must remain offline until the wider
startup checks pass. Restoring this data grants no trading authority.

## What belongs in a local snapshot

- Export a repeatable, read-only view of the planning journal, including
  listing observations, the rolling panel, staged openings, decisions,
  simulator receipts, disputes, unresolved intents and the controller
  chain. Preserve the simulated account UUID, latest publication date and
  dispute identity sequence including its next-call behavior.
- Check every planning dispute before export and again after import, even
  for the first snapshot. Require a positive sequence below the next
  allocation, a finite recording time, distinct nonblank request IDs and
  the original plan for the disputed opening session. Allow gaps from
  retries. Keep incoming evidence as a JSON object, including legacy
  reports and selections without a second published plan. A pending row
  has no review fields. A completed review needs a finite review time,
  `confirm-original` or `retire`, and evidence that contains more than
  whitespace. Retention separately checks that earlier evidence and
  completed reviews have not changed.
- Take a separate view of the dedicated PAPER journal. Keep the original
  `rc1-pg16-v1` bytes for an unused database, including the two older
  empty approval layouts. Reject a PAPER binding or PAPER intent in
  planning. The two databases do not share a transaction.
- Use the private local sockets, known roles and initialized schemas. Hold
  the account locks during capture and fail promptly on contention. The
  outer backup process checks the installed host binding and guards file
  collection. Preserve the original state on failure.
- Write local, unencrypted owner-only files. Each table contributes one
  PostgreSQL 16 binary COPY stream ordered by its unique key. The format
  fixes the database, tables and columns in application code. Reject
  unknown relations, columns or sequence state that the format cannot
  preserve. Keep the row counts and digests in the manifest. No role
  definitions, database settings files, login credentials, executable SQL,
  service configuration or host-specific paths are imported.

## Populated PAPER journals

The database exporter accepts a populated journal only when the caller
opts in with `include_paper=True`. Leave that option off in the scheduled
backup until rotation also protects the PAPER history. Use `rc1-pg16-v2`
for the populated case and include the distinct bound PAPER UUID only
in the private manifest. Require the current schema and the dedicated
[RC1 approval and submission coordinator](rebuild-paper-check.md) in
the same database. Refuse generic plans and unbound or mixed histories.

Acquire shared account and dispute locks without waiting before taking
each repeatable snapshot. Hold both journals while checking that every
approved proposal references its recorded planning publication, plan
digest and opening date. Release the PAPER locks before copying the
larger simulation. Check both dispute sequences and preserve every
pending or reviewed dispute.

Recheck the original approvals, nonce, account, order of legs, client
IDs and sizes on export and restore. Keep exact outcomes, including
UNKNOWN, and the original claim owner for every dispatched or uncertain
leg. Only a proven pre-dispatch deadline refusal can lack a claim.
Check quiet receipts, verification timestamps and any
[reviewed exclusions and cash evidence](rebuild-reviewed-resolution.md).
An incomplete opening needs no new verification to be backed up. Never
clear a hold, infer settlement or contact a broker during these checks.

## Local restore and qualification

Validate the manifest and all expected files before creating a new private
directory. Provision fresh PostgreSQL 16 journals with local peer access,
no TCP listeners, and a new cluster identity. Load only the known columns
in dependency order, using the installed release's schema and constraints.
Set the saved identity sequence and compare the restored streams, row
counts, account and session to the original. Regenerate the local paths
and preserve the prior simulated UUID. For a populated snapshot set the
new PAPER database to read-only by default and revoke the local PAPER
role's table writes, including new intents and claims. Verify these
protections on a fresh connection. Keep the approvals as evidence and
the original database as the sole writer. Restoring a snapshot cannot
authorize later dispatch, which requires separate account reconciliation
and host authorization. Stop the temporary postmaster. A failed import
stays in an unqualified new directory and cannot replace the running state.

The enclosing backup must also check all external evidence, bind the release
and run its offline drill before accepting a generation. A checksum detects
accidental changes. Only accept a trusted local snapshot. A matching copy
cannot fill missing days or establish the outcome of an unknown order.
