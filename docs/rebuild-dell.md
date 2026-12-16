# Parallel RC1 installation on the Dell

The legacy installation, volumes, databases, scheduled jobs, backups and
broker account belong to main. Leave them running unchanged. Use an unused
Linux user environment, a separate release directory, distinct project and
data roots, and separate PostgreSQL databases for planning and PAPER.
Do not copy the old account, journal, state, service files or environment.
Use reviewed rebuild revisions only. An inventory is never permission to
start timers or place orders.

For a new rehearsal after installation, follow the [fresh cold start](rebuild-formation.md).
It fetches fresh Alpaca history and current OpenFIGI classifications,
then warms the book and controller before returning a target. Do not treat
a cash-only first ranking as a completed cold start.

## First visit

Run `python -I -B rebuild/deploy/inventory.py` in the proposed checkout with
Python 3.12 on Windows and separately inside the intended Linux guest, if
already available. Use an existing directory on the proposed data volume
as the optional argument. No elevation is needed. The script reports free
space on that volume, host memory and CPU capacity, time zone support,
local tool availability and selected Linux service facts. A missing value
means unobserved. It does not start WSL, query databases or read credentials.
The archive flag detects the two receipt files only. It never verifies a ZIP.

Local Codex should additionally report the intended guest type, resource
limits, Windows sleep policy, existing Stocker job schedules and service
port conflicts. In an already authorized read-only session summarize legacy
table purposes, sizes and date coverage for raw and adjusted prices, volume,
listing evidence and corporate actions. Report gaps and data provenance.
Omit private paths, connection strings, ticker-level payloads and account IDs.
Keep evidence acquisition separate from the runtime. If unobserved, say so.

Compare free space against the measured import size, temporary work and
retained daily captures. Prove wake and restart across a real Windows reboot,
persistent storage and independent New York exchange time before enabling
any shadow timer. A running user manager alone cannot prove these properties.
Follow the [trading-day contract](rebuild-trading-day.md#optional-rc1-shadow-evening).
The first complete session on this host must be a no-submission observation.
