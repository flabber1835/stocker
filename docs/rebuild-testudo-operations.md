# Testudo local backups and health

Use a private Linux directory for Testudo alone. This facility covers sealed
research exports. It never traverses a deployment directory, accesses a broker,
starts a service or enables trading. Keep the collector and the running
installation independent of every backup and alert outcome.

On the Dell's WSL installation every export, copy, restore and capacity
check requires the independently provisioned C drive pin and a 10 GiB
reserve on both filesystems. A missing, unexpected or unmounted drive
is a failed check. Native Linux keeps its local filesystem reserve and
does not require a Windows volume.

The producer takes a consistent, data-only journal export under the writer
lock, validates the last committed pair against the retained checkpoint,
and includes only credential-free data. Exclude settings, service files,
roles, authorizations, payment keys and provider credentials. Do not copy
an active PostgreSQL directory. Every source is a private flat directory
(mode 0700, regular single-link files 0600) with a separately pinned SHA-256
of the exact bytes of `manifest.json`. The manifest fields are

* `format` equal to `testudo-backup/1`, and `identity` equal to the original
  cycle key (64 lowercase hex digits).
* `due` and `close` as ISO exchange dates for the scheduled backup and the
  last committed research close. A stalled journal can be backed up.
* `captured` as a boolean indicating a verified provider receipt for the due
  date. Never claim that an inferred historical observation is a receipt.
* `files` mapping each allowed basename to its SHA-256. Require `research.dump`,
  `history.json.gz`, `links.json` and `checkpoint.json`. A captured session
  also requires `collector.dump`, `receipts.json.gz`, `market.json.gz` and
  `capture-index.json`. The index pins every archived receipt and batch across
  rotations. Start with a new vault and keep unindexed experimental exports
  separate.
  After a missed capture, retain the last available collector files, set
  `captured` to false and record the last committed close. A new generation
  must include every filename retained in earlier generations. The other
  optional files are `boundary.json.gz`, `recovery.json` and `account.json`.
  Only scheduled exports with the reconstruction metadata can qualify for
  a blank-host drill.

Use the installed Testudo environment to run `python -IB deploy/testudo_ops.py`
with one of the following argument sets. The vault must already exist with
mode 0700. Retain pins independently of the vault.

* `backup SOURCE VAULT PIN` locks the vault, validates the source, copies
  into private staging, restores to a second scratch directory and verifies
  file hashes before atomic publication. An identical retry reuses the
  generation. A changed same-day retry must advance the committed close
  or gain a receipt and must preserve the prior coverage. Keep the latest
  seven distinct exchange days. Before rotation check all generations,
  including identity, dates and hashes. Damaged generations, missing coverage
  and a regressed clock prevent rotation. Ignore unrelated entries.
  If interrupted after publication of an improved copy, repeat that day's
  backup with the improved pin before advancing to the next day. An
  interrupted retirement leaves a private `.retired-testudo-...` directory.
  Review the retained generations and move the remnant outside the vault
  before resuming. Never infer permission to remove a partial directory.
* `check VAULT DUE PIN` verifies the requested generation, space reserve
  and freshness. A missing collection or stale close raises a local alert
  even when the backup is intact. Schedule this separately from the backup
  so an absent generation also alerts. The scheduler supplies the latest
  expected closed exchange day independently of any stored manifest.
  Consume the status as private JSON
  in the Linux journal. No notification provider is involved.
* `restore VAULT DUE PIN NEW_DIRECTORY` restores only to a fresh path outside
  the vault. The restore checks byte equality. The separate release-specific
  loader must prove that the logical data import, journal chain and checkpoint
  agree in an isolated database before any recovery can be accepted.

The vault is unencrypted. File hashes detect changed bytes given the trusted
pin. They do not establish the correctness of the exported journal, the
reconstruction or a producer's classification of private data.
