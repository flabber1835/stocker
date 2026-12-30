# Release 4 • Portable Max archive and detached recovery

## Accepted starting point

For a new, **detached** installation, trust the approved December 24, 2026
v7 boundary after verifying all four independent release pins. Retain the
original snapshot, compressed seed, initial action terms and identifiers
permanently. These bytes and the reviewed software are sufficient to start
the daily replay. No provider history or 2016 download is required. This
decision is scoped to detached recovery. The original [launch and historical
regeneration procedure](aegis-max-cold-start.md) remains available for
investigating a defect. Preserve its original research inputs, software and
manifest independently, including the distinction between reconstructed
and native history. An epoch checkpoint alone cannot reproduce raw history.
Provide a separate, private, explicitly inventoried preservation path for
those irreplaceable source files. Never treat it as executable content.

## Publication and ownership

Use an offline exporter under `rebuild/aegis_backup` with one publisher per
archive. Start from a complete [Release 2](aegis-invested-backup.md)
generation with independently retained SHA-256 and Max lineage. Run the
entire invested drill before splitting. Refuse newer, uncommitted inputs.
Leave original backups, verification, Windows schedules and monitoring intact.
No changes to the trading installations, execution policy, accounts or timers.

* Store unencrypted, content-addressed Aegis frames under separate shared and
  private roots. Stage privately, publish exclusively, sync, and verify existing
  bytes on retry. Check all references by digest. Keep an immutable dated
  record per accepted observation. Reject conflicting same-day additions and
  gaps. Corrections arrive as new evidence in a later session. An exceptional
  replacement requires independent review and a separate archive.
* Share only the pinned boundary, native market rows (including the exact
  compressed bytes, full eligible and excluded security catalog, identities,
  prices, actions and receipt), dated Max supplement and replay fingerprints.
  Retain the original shadow table proof. Keep observations through the
  cutoff when present. The market stream is common to every book. Include
  no arbitrary vault tree, live configuration, broker records or approvals.
* The versioned shared manifest binds the boundary, ordered day pins, reviewed
  application identity, close, lineage and reconstructed strategy proofs.
  Rebuild the strategy from inputs and compare every accepted entry and the
  complete checkpoint. One instance covers Wealth Core, 60 voting seats,
  warming books and exposure. The private account generation references that
  exact shared manifest, holds the original mandate and journal, PAPER table
  and sequence proofs, reviews, incident and stop evidence, and preserves
  source provenance. No lookup by latest time or account nickname.
* A successful receipt requires a second, detached verification using only the
  separated files. Write a final immutable receipt keyed by the original
  digest under the private root. Keep independent receipts outside the archive and a second
  protected copy of the archive. Do not prune the epoch, source preservation
  files, daily records, referenced manifests or existing backups. Interrupted
  jobs can leave unreferenced immutable objects. They grant no authority.
  No automated deletion or activation is part of this change.

## Restore and qualification

Use approved local code, isolated Linux Python and disposable PostgreSQL 16
over a private Unix socket. Accept no SQL or programs from the input. Insert
verified market rows using parameters, check the original table proof, then
run ordinary cold replay and restart checks through a read-only connection.
Require an independent lineage and manifest digest. Check exact XNYS coverage,
context bytes, receipt, history, ballot, holdings, checkpoint and exposure.
Reproduce independently in fresh directories and fail on any difference.
No market fetch, old installation, private archive or broker identity is
required on the shared path. A retained result is a new owner-only directory
with a permanent HOLD and completion evidence written last.

For the same account only, verify the private digest, exact shared binding,
original stops, authorization, data-only journal and all opening and command
checks in the existing invested verifier. Retain uncertainty and never infer
executions from positions. A held or stale capture stays identified as such.
Different accounts use only shared material. Every recovery stays detached,
with trading disabled. Reconciliation with a real account, provisioning,
deployment and activation remain separate owner decisions.

## Operator procedure

Use the reviewed Testudo release in a clean Linux environment with Python
3.12, its locked dependencies and trusted PostgreSQL 16 tools. Run as an
unprivileged user with no broker or PG variables. On the original WSL host
use the interpreter and clean environment in the [Windows
runbook](aegis-backup-windows.md). Use the existing protected SMB fetch to
stage an exact verified original. Use the receipt from that generation.
Start with two empty, absolute, separate Linux directories owned by that user
with mode 0700. Never place a private store or recovery under a shared one.
The tools require Linux exclusive rename support and private scratch space on
`/var/tmp`. Reserve the existing 10 GiB margin plus working space.

From `rebuild` run the following commands, substituting the paths and pins.

```sh
python -IB aegis_backup/portable.py split "$source" "$source_sha256" "$lineage" "$shared" "$private"
python -IB aegis_backup/portable.py warm "$shared" "$shared_sha256" "$lineage" --pg-bin "$pg_bin" --retain "$new"
python -IB aegis_backup/portable.py recover "$shared" "$shared_sha256" "$lineage" "$private" "$account_sha256" --pg-bin "$pg_bin" --retain "$same"
```

Run `split` once for each verified generation using the same two roots.
It uses the existing release's PG16 path. The output supplies
`shared_sha256`, `account_sha256` and `lineage`. Keep that full receipt
private. Transfer only the shared directory, its digest and lineage to a new
account. The shared directory includes a role marker, dated digest files and
immutable frames named by digest. Two backups with identical accepted inputs
reuse the same epoch, market frames and strategy manifest. Each private
frame is a complete account snapshot requiring its exact shared version.
The original frozen research ZIP also contains its historical source paths.
Keep all stores private to their authorized users.

On a separate machine, provision the reviewed code, runtime and PG16 binaries
independently of archive content. Set `pg_bin` to the trusted binary directory.
Omit `--retain` for a disposable drill. Otherwise use an absent destination
under a private parent. A valid retained recovery has both `HOLD` and
`verified.json`. Keep the referenced shared store for future replays. A
missing receipt, interrupted staging directory, conflict or failed verification
requires inspection. Never clear a hold, repoint a date or remove a prior
generation to force success. These are offline commands. The existing scheduled
task continues to create full backups until a separate deployment decision.

### Preserve the original historical research sources once

Use the original Windows or Linux research machine and a new output path
outside the sources under an owner-private parent. On Windows verify the
inherited ACL on that parent first. This can require several GB. Store this
copy separately from the shared and account roots. Keep the reviewed
repository revision and original research runtime alongside it independently.

```sh
python -IB tools/aegis_preserve_epoch.py preserve --v5 "$v5" --research "$research" --output "$originals"
python -IB tools/aegis_preserve_epoch.py verify --archive "$originals"
```

The pinned ZIP lists the exact original input paths and hashes and identifies
overrides which must stay absent. Preservation copies just this inventory
and the ZIP, verifies them again at the new location and writes the receipt
last. It never runs the historical adapter. A separate investigation may
use the verified `v5` and `research` subdirectories with the original procedure.
