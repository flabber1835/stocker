# Prepare a private handover comparison

Use an initialized, unused PAPER journal with its own coordinator and a
different planning database. Use the same environment as the
[supervised terminal](rebuild-paper-check.md). Keep the private inputs
outside the repository, captures and backups. Use absolute Linux paths,
owner-only directories (0700) and a single-link reviewed statement (0600).

Prepare a JSON object containing the [reviewed inventory fields](rebuild-migration-inventory.md)
directly at the top level. Select `rehearsal` for a dry run. Reconcile
the statement independently. The tool must never manufacture the statement
from the same broker reads used to check it. In the opening window after
the first minute, use a new output filename. Start in the verified
release directory and run both commands with its own interpreter.

```sh
cd rebuild
../.venv/bin/python -B -m stocker_batch.rc1_migration_input "$STATEMENT" "$INPUT"
../.venv/bin/python -B -m stocker_batch.rc1_paper_check "$CLOSE" "$INPUT" --observe
```

While holding the account lock, reject a previously bound or used
journal before contacting the broker. Compare the statement to the pinned
account, load the verified prior closes and prepare the
[private preview input](rebuild-migration-preview.md). Leave the top-level
account identifier to the independent client binding. Save a complete
new file only. Show the opening date, mode and digest on success.
The second command independently repeats the observation. Check that
the digest matches and inspect every proposed difference privately.
If either check fails, resolve the discrepancy and start again with a
new output file. Neither command records an approval or submits orders.

For an actual [handover](rebuild-migration.md) first obtain separate
permission, disable legacy submission and restarts, reconcile all
pending work and review a final statement in `handover` mode. Repeat
both commands. Preparation never creates an operator release.
