# Import a reviewed RC1 starting panel

For every **new cold start** use the [fresh formation command](rebuild-formation.md).
It downloads both providers again and warms the portfolio and controller.
This import procedure is for examining an existing capture only.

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

## Fresh online origin

Run `python -B -m stocker_batch.rc1_online SESSION DIRECTORY` from the
reviewed rebuild with the dedicated planning connection and read-only
market access. Use a new private directory for the completed New York
session. Reuse that directory only to resume the same acquisition.
The command checks the dedicated PAPER identity with a read-only request.
It cannot read holdings, submit orders, seed cash or publish decisions.

Start with a complete classified inventory observed on that session.
Compare its stock IDs, tickers and exchanges with a fresh active-stock
list before and after capture. Reject a used planning journal. Record the
complete dated action ranges and expired monthly reference pages. For
remaining stocks with qualifying dividend evidence, check the CUSIP through
the active-asset endpoint. Reject conflicts. Require primary exchange
auction closes with literal symbols from the proposed start through the
completed close. Begin at midnight
in New York with the session's explicit UTC offset. A date alone can
include the previous evening. Keep rejecting out-of-range dates and
bound the end to a time covered by the SIP delay.
Save checksummed, request-specific pages in private storage. Stop on
incomplete pagination, a bad checksum or a date change.

Check the ordinary 167-session listing gate before the full 300-session
price capture. Screen the resulting evidence again with those prices and
corporate actions. Leave other listings at their actual observed dates.
Never fabricate an earlier inventory. Save the qualified intervals in
`online-intervals.json` with a reference to the evidence digest. Report
the number of covered and short listings for economic review. This can
exclude stocks without dated evidence, especially newly listed or thinly
traded stocks. It cannot establish historical index membership.

The command only prepares files. Repeat the command with `--verify` and
only the planning DSN to replay the checks without network access. Require
the same counts and byte-identical listing intervals. Then use the offline
inspection and digest acceptance above with those exact intervals. Confirm
that the reviewed digest matches the installed origin and that a repeat
reuses it. Leave the simulated book empty until initial cash is explicitly
reviewed. Keep the original offline import and ongoing daily paths unchanged.
