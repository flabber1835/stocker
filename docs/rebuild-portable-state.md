# Portable database state for local RC1 recovery

The [trading day](rebuild-trading-day.md) keeps the simulated journal and
the separate PAPER journal apart. This first recovery format covers the
private PostgreSQL 16 installation created by `deploy/provision.py` while
PAPER is disabled. A restored copy must remain offline until the wider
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
- Take a separate view of the dedicated PAPER journal. Require it to be
  unused. Reject a binding, approval, claim, intent or any other row there.
  Reject a PAPER binding or PAPER intent in planning. This does not claim a
  shared transaction across two funded databases. Recovery of an account
  with activity requires a separate review of execution and reconciliation.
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

## Local restore and qualification

Validate the manifest and all expected files before creating a new private
directory. Provision fresh PostgreSQL 16 journals with local peer access,
no TCP listeners, and a new cluster identity. Load only the known columns
in dependency order, using the installed release's schema and constraints.
Set the saved identity sequence and compare the restored streams, row
counts, account and session to the original. Regenerate the local paths
and preserve the prior simulated UUID. Stop the temporary postmaster. A
failed import stays in an unqualified new directory and cannot replace the
running state.

The enclosing backup must also check all external evidence, bind the release
and run its offline drill before accepting a generation. A checksum detects
accidental changes. Only accept a trusted local snapshot. A matching copy
cannot fill missing days or establish the outcome of an unknown order.
