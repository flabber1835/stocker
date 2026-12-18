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

## Optional automatic startup for the RC1 simulator

Keep the Windows task, user services and timer disabled through host
qualification. Never repoint a legacy job. Only the existing independent
review process may supply the dated review. Failure to supply it blocks
the run and alerts the operator after the retry window.

### Prepare without installing

Use the isolated Linux login, a verified release bundle with its own
`.venv`, PostgreSQL 16 runtime and exact `REVISION`, and a separately
provisioned private state directory. The release and state may have
different revision names. Keep the journal at its original absolute path.
Before staging, check the installed release from a separate trusted
checkout using the system Python. On the trusted builder, run the same
command with `record` in place of `verify` and omit the last argument.
Retain that SHA-256 separately with the approved revision. Never use a
fresh measurement of an unverified copy as the expected value.

```sh
python3 -IB rebuild/deploy/release_digest.py verify "$RELEASE" "$REVISION" "$EXPECTED_SHA256"
```

Stop on any error. Measure a completed, idle, self-contained Linux bundle
with `REVISION`, `rebuild`, `runtime` and `.venv`. Include names, file modes,
contents and internal link destinations. Require the interpreter and
PostgreSQL programs inside the release. Use a private virtual environment
with internal links or copies. Keep mutable files outside the release.
Repeat after copying and before activation. A new installation with
different paths or installed bytes requires a newly qualified digest.

From the release directory run the following with the full reviewed SHA,
absolute private state path and a new staging directory.

```sh
.venv/bin/python -IB rebuild/deploy/shadow_host.py stage "$REVISION" "$STATE" "$STAGE"
systemd-analyze --user verify "$STAGE"/*.service "$STAGE"/*.timer
```

Staging renders absolute paths and pins the application files in `rebuild`,
the expected revision and the simulation identity, including the PostgreSQL
cluster identifier. Each startup rechecks this application digest. Changes
require fresh staging and separate approval. This fast check complements
the full release check above. These checks detect changes to the files
inside a trusted bundle. Qualify external system libraries and any base
Python installation separately. Use the trusted checkout for full checks
because a modified launcher cannot independently establish its own integrity.
Staging never registers, starts, enables or stops a job.
Inspect the staged files before any separate installation. The startup
check refuses another release, another simulation, non-private or
redirected state, a database listener on the network, or an unexpected
socket. It never creates a database or tries to stop an existing one.

### Startup and failure handling

After host qualification and separate approval, the Windows startup task
must run under the Windows owner of the distribution. On Windows, run
`rebuild/deploy/New-RC1StartupTask.ps1` from a private, stable copy of
the deployment scripts. It builds a disabled task definition in memory
for inspection. It neither registers the task nor stores a password.
The startup trigger uses the current owner at limited privilege with
three retries at five-minute intervals. Verify that this noninteractive
login can access the distribution before approval. Its sibling
`Start-RC1Host.ps1` keeps Ubuntu open as the dedicated Linux login.
It needs a persistent Linux user manager. Verify the distribution, local
wake policy and startup without an interactive login on this host. The
Windows task must report and retry a failed launcher. Running the launcher
alone does not install or enable any Linux job.

The RC1 user database service starts with the user manager and waits for
PostgreSQL readiness. The evening service also requires it and runs
only after it is ready. One timer owns the evening service. Each launch
starts with a clean environment. Only the provisioned shadow settings
and, when supplied, the three dedicated read bindings are admitted.
If read access has been approved, keep the three bindings in a private owner-only `market.env` alongside
`shadow.env`, one shell-quoted assignment per line. No shell evaluates
the file. Never copy the legacy account or supply a PAPER journal.
The simulator can replay an already captured day without new credentials.
Acquiring a new day still requires dedicated access and a valid review.

Service or timer failure writes a persistent `RC1-ATTENTION` marker in
the Linux home and a local error in the journal. Inspect the failed unit
and the redacted evening result with `journalctl --user -u 'stocker-rc1-*'`.
A subsequent success never clears the marker. Resolve the cause, compare
the last completed session and plan, and explicitly replay gaps in order
before acknowledging it. A stopped host cannot issue a local alert.
No notification goes to an outside service.
