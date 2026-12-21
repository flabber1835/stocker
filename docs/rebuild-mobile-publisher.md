# Private mobile snapshot publisher

Run only inside a qualified Linux release as its isolated user. The
publisher never starts a service. The optional collector can run the
same command from Windows through WSL with an empty environment and
a 90-second outer timeout.

```text
<release>/.venv/bin/python -IB <release>/rebuild/deploy/mobile.py --config /private/config.json --stdout
<release>/.venv/bin/python -IB <release>/rebuild/deploy/mobile.py --config /private/config.json --output /private/export/view.json
```

Use a private 0600 UTF-8 JSON object with integer `version` 1, distinct
canonical `paper` and `shadow` UUIDs, and `socket` set to the absolute
path of the RC1 PostgreSQL socket directory. Connect only to the fixed
planning and PAPER databases as their existing RC1 roles. Require
read-only repeatable transactions with short statement and lock timeouts.
Do not put database URLs, tokens or broker credentials in this file.

The Windows monitor passes `--state STATE` to bind the publisher to
the same installation as the health probe. Require the private directory
and an exact match between the configured socket and `STATE/socket`
before reading either journal. A mismatch returns exit code 78 and no
snapshot. Standalone publication without this optional check remains
available.

The publisher uses only the [local journals](rebuild-mobile-sources.md)
and the installed exchange calendar. Include the next scheduled opening
in UTC as nextOpen when available, independently of journal availability.
Include previous from the same verified decision as the plan target.
The viewer also accepts earlier version 2 snapshots without these fields.
When upgrading only the display, the Windows monitor may use a separately
verified publisher directory with the installed Python runtime. Keep the
health probe on the actual trading release and revision. Never replace
the trading release or its pinned application in place.
It accepts no provider configuration and makes no broker requests.
Keep configuration outside the export directory. All paths are absolute
and all private directories are owned by the operator with mode 0700.

Emit one UTF-8 JSON line. Display version 2 has a UTC `observed`
timestamp, `plan` with all twenty Wealth Core slots, `fills` and named
`health` checks. Include no account section. Use Wealth Core and Alpaca
fills as labels. Preserve small fractional shares as fixed-point strings.
A missing source returns null and a failed check with a fixed explanation.
Only the filtered snapshot is suitable for the private viewer. A successful
exit includes partial observations and makes no claim that trading is
running. Reject clock regression and reports taking 90 seconds or more.
The viewer independently expires snapshots after 15 minutes.

File mode publishes by replacing only `view.json` in the selected private
directory after syncing a 0600 temporary file. Configuration and output
failures return nonzero with no snapshot on stdout. The collector must
retain the original observation timestamp and treat failure as unavailable.
