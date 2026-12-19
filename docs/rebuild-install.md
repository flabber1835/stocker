# Provision a private Linux rehearsal

Use an unused, unprivileged Linux login on the intended guest. Review the
host inventory and reserve enough durable, local space. Use a new directory
under the user's private home on a Linux filesystem. Keep the release,
runtime and legacy deployment separate. Never point this procedure at any
existing data directory. Confirm the approved rebuild commit in a clean
checkout at ~/stocker-rc1 before continuing. PostgreSQL 16 binaries and
Python 3.12 with venv must already be installed. The reviewed dependency
hashes cover CPython 3.12 on x86-64 Linux with glibc. For another target
qualify its wheel set first. Keep the versions and SHA-256 values together
when updating packages. Verify the downloaded wheels independently before
reviewing a change to the lock.

```bash
cd ~/stocker-rc1
umask 077
python3.12 -m venv .venv
.venv/bin/python -m pip install --require-hashes --only-binary=:all: --no-deps -r rebuild/requirements.txt
.venv/bin/python -m pip check
export PG_BIN=/usr/lib/postgresql/16/bin
export RC1_HOME="$HOME/rc1-private"
.venv/bin/python -I -B rebuild/deploy/provision.py "$PG_BIN" "$RC1_HOME"
```

For commands using the shared manual database connection, including
`init-db` and `init-paper-db`, an initial connection failure
returns a nonzero exit and the fixed reason `DATABASE_CONNECTION_FAILED`.
Do not print connection parameters or raw driver errors. This diagnostic
applies only to initial connection setup and cannot resolve an order.

Provisioning creates a fresh, checksummed cluster with peer authentication
only on a private Unix socket. The login owns the cluster. The two journal
roles have no superuser privileges or access to one another's database.
PAPER uses its own journal as coordinator. The OS login is trusted with both.
The bootstrap uses only the two schema initialization commands. It ignores
inherited connection settings, produces private environment files without
keys, stops its own server and reports success only after shutdown. A failed
installation must be investigated and retained separately. Never retry in
the same directory or start an incomplete cluster.

## Private PostgreSQL logs

New RC1 clusters use the PostgreSQL collector. Each hour in UTC gets one
private file under `data/log`. PostgreSQL reuses a slot on the next
week's time-based rotation. Keep logs out of snapshots and the shared
system journal. The original `postgres.log` remains the small startup
diagnostic file before collector handoff. Existing clusters and their
configuration stay untouched. A cluster without the hourly collector
will report missing slots on every watch until a planned migration.

The dashboard watch separately warns about a log file of 64 MiB or larger,
or an unreadable log directory. Inspect the server locally before taking
action. Check sizes and names only. Do not publish log contents or remove
any files. The 168 slots bound filenames during continuous operation.
Startup can append to an old slot, and bursts within one hour can exceed
the threshold. This check does not enforce a byte quota or affect trading.

## Manual restart and verification

```bash
test -f "$RC1_HOME/initialized" || exit 1
"$PG_BIN/pg_ctl" -D "$RC1_HOME/data" -l "$RC1_HOME/postgres.log" -w start
cd ~/stocker-rc1/rebuild
(
  set -a
  . "$RC1_HOME/shadow.env"
  set +a
  "$PG_BIN/psql" "$STOCKER_PLANNING_DSN" -X -c 'SHOW fsync'
  ../.venv/bin/python -B -m stocker_batch rc1-history-coverage "$SESSION"
)
"$PG_BIN/pg_ctl" -D "$RC1_HOME/data" -m fast -w stop
```

Set SESSION to a completed exchange day. Expect a missing inventory before
data acquisition. Recheck after a cold restart. Use an isolated shell for
each journal. The shadow UUID is simulated. Keep paper.env separate.
No service or timer is installed. This prepares storage only. Host timing,
data migration, independent replay and broker qualification remain separate.
