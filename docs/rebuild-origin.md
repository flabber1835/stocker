# Import a reviewed RC1 starting panel

Only use a trusted private staging copy of native RC1 captures on Linux.
Keep the original files, reviewed listing intervals and independently
verified source checksums. The legacy database and research bundles have
different semantics. Do not restore them into Stocker, copy their journals,
or interpret a matching ticker as proof of ownership. If native files are
unavailable, use the ordinary new capture process and compare its economic
inputs with the independent source before proceeding.

Use an isolated planning database initialized with `init-db`. Acquire the
dated inventory with `refresh-rc1-universe` on its actual observation
day. Inspect `rc1-history-coverage` with reviewed listing intervals.
Work from the pinned release's `rebuild/` directory. Set SESSION to the
completed exchange session, CAPTURE to the absolute writable staging
directory containing the original SIP and action chunks, and INTERVALS to
the reviewed listing file. Only the planning DSN is needed for these steps.

```bash
python -B -m stocker_batch.rc1_import "$SESSION" "$CAPTURE" --intervals "$INTERVALS"
python -B -m stocker_batch.rc1_import "$SESSION" "$CAPTURE" --intervals "$INTERVALS" --accept "$PANEL_SHA256"
```

Inspection takes the ordinary collection locks and can create local lock
files. It never writes a panel or calls providers. Check its dates, counts
and panel digest before setting PANEL_SHA256. This digest identifies the
normalized 300-session panel and interval evidence on this runtime. It does
not authenticate a vendor or replace original file checksums. Acceptance
reconstructs the panel under the same lock and atomically installs it only
on a match. A repeat acceptance recognizes the installed origin by digest.
An existing subsequent panel blocks migration. Never rewind a journal.

Next use `project-rc1-close` with a fresh simulated UUID and explicitly
reviewed cash. No orders, balances, approvals, service state or execution
authority cross this boundary. Capture the plan and compare a second
independent projection before continuing the evening rehearsal.
