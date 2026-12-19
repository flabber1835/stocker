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

By default the account section is unavailable and there is no network
request. The optional `market` path names a separate 0600 `mobile.env`
with only the three existing Alpaca PAPER bindings. The configured
account ID and broker response must independently match the PAPER pin.
This enables only the two read requests described in the
[sources](rebuild-mobile-sources.md). Never fall back to trading
configuration or inherited bindings. Keep configuration and bindings
outside the export directory. All paths are absolute and all private
directories are owned by the operator with mode 0700.

Emit one UTF-8 JSON line. Version 1 has a UTC `observed` timestamp,
`account`, `plan`, `fills` and named `health` checks. Use Alpaca, Wealth
Core and Alpaca fills as labels. Preserve small fractional shares as
fixed-point strings and publish a single unsigned zero for zero values.
A missing source returns null and a failed check with a fixed explanation.
Only the filtered snapshot is suitable for the private viewer. A
successful exit includes partial observations and makes no claim that
trading is running. Reject clock regression and reports taking 90 seconds
or more. The viewer independently expires snapshots after 15 minutes.

File mode publishes by replacing only `view.json` in the selected private
directory after syncing a 0600 temporary file. Configuration and output
failures return nonzero with no snapshot on stdout. The collector must
retain the original observation timestamp and treat failure as unavailable.
