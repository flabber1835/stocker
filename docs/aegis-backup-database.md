# Aegis Max invested database backup

An invested PAPER installation needs both the execution journal and the
market observations from which the Max books can be rebuilt. Keep these
separate in the private, authenticated backup generation. Retain the epoch,
dated supplements, release and authority evidence independently. Restoring
these databases cannot grant trading permission or resolve an unknown fill.

## Capture

The backup caller holds the Max daily writer lock. Open only the configured
local PostgreSQL 16 socket, using read-only connections with no TCP listener.
Before taking snapshots, take the PAPER account lock and shared local-report
and review locks in that order without waiting. Hold these session locks
through both dumps. A busy journal requires a later attempt. Preserve the
bound PAPER account, including pending approvals, reviews, rejected inputs,
disputes, preflight rows, all receipts and UNKNOWN intents, and every
submission claim. Never require a clean account to take a backup.

Export a repeatable-read snapshot per database and bind each custom-format,
data-only pg_dump to its own snapshot. Compare every table's binary COPY
digest and count in stable key order. Record the dispute identity sequence
including its called flag and recheck it because sequences are not MVCC
data. Record the archive digests and these facts in database.json alongside
paper.dump and shadow.dump. Never export connection settings or roles.
The caller verifies the cross-database date and lineage through replay.

Use the eight stocker_rebuild tables in the RC1 PAPER schema and the
testudo_evidence.days table from testudo_shadow. Its original compressed
observations include native receipts and all data required by Max cold
reconstruction. The separate Testudo research books and planning collector
remain the responsibility of their own backup procedures.

## Detached verification

The caller first authenticates the generation against an independently
retained pin. Check the private file inventory and both digests before
loading. Start a new, disposable PostgreSQL 16 instance in private scratch
space, with peer authentication and only a private Unix socket. Supply no
production connection parameters. Verify database, role and cluster path.

Initialize the two empty schemas from the reviewed code. Run pg_restore
only as a decoder without a database connection. Accept the exact COPY
headers and row streams for the fixed tables once each. Execute only local
COPY commands and a parameterized restoration of the verified sequence.
Never execute SQL, DDL, triggers or other code from an archive. The shadow
immutability trigger comes from the installed schema definition.

Recompute and compare all row proofs before returning read-only autocommit
connections for replay and reconciliation. Use an unprivileged reader with
SELECT access. On exit stop the disposable server and remove only its own
scratch directory. Retain scratch for inspection if a stop cannot be proved.
No restore operation can publish the result into an active installation.
