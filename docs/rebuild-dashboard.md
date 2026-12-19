# Local RC1 dashboard

## Presentation boundary

Use an original 8-bit blue screen theme with a lavender surround, a
pixel wordmark, accent stripes, a monospace grid and clear mode badges.
The theme is independent of data collection, approval and execution.
Label slots 01 through 20 in both the holdings and planned changes,
matching the mobile display. Keep stored indices 0 through 19 unchanged.
Edit the custom properties in `dashboard.css` to recolor the display or
replace the stylesheet to change its layout. The markup keeps semantic
headings, tables and date labels. Charts use the same theme tokens.
Allow narrow tables to scroll within the screen and leave the date,
simulation label and unavailable state visible without a script.
Keep the local report self-contained. The private mobile viewer may
reuse this theme without acquiring database or trading access.

Render a private, self-contained HTML file from the shadow snapshot in
[the daily contract](rebuild-trading-day.md). The reader and renderer run
as separate processes. The renderer consumes JSON on standard input, never
connects to a database, loads remote assets or accepts operational commands.
It needs no service, listener or secrets. Open the file on the Dell.
A report is a dated snapshot, not a current trading authorization. Display
the requested close and next opening prominently, including when revisiting
an old file. The simulator equity is explicitly separate from Wealth Core.
A shadow view cannot say whether a broker order filled.

From `rebuild/` under a private Linux account with the read-only reader
installed, set SESSION to the expected YYYY-MM-DD exchange close and REPORT
to a private destination. Run after publication and again after recovery.
Only rename a finished file. Capture the pipeline exit code even for a
blocked snapshot. On any error treat a previously opened page as historical.

```bash
umask 077
set -o pipefail
tmp=$(mktemp "${REPORT:?}.XXXXXXXX") || exit 1
python -B -m stocker_batch.rc1_report "${SESSION:?}" |
  python -B -m stocker_batch.dashboard "$SESSION" > "$tmp"
status=$?
test -s "$tmp" && mv -- "$tmp" "$REPORT" || exit 1
exit "$status"
```

A refused or mismatched snapshot replaces the page with an unavailable
notice and exits nonzero. Keep the HTML outside the checkout and sync
folders. Do not use a shared folder to serve portfolio information.
