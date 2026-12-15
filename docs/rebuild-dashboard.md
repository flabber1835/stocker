# Local RC1 dashboard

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
