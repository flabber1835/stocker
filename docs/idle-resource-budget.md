# Idle resource budget for local PAPER

**Decision, 2026-12-06.** Qualify the redesign locally before PR delivery.
Success requires restart-safe ownership and real open/close/recovery tests,
under 0.5% of all 16 guest CPUs over an hour including ordinary backup renewals,
and sustained Windows headroom. The current measurement is 2.83% with no
WSL reclaim-eligible two-minute windows. Use a counters-only run for RAM
acceptance, with query-duration logging off and no forced cache eviction.

## Collector admission and cadence

Keep broker access in its established bounded child. A private persistent
read-only PostgreSQL session can reject empty PAPER fill work in the parent.
The same statement used by the child selects only the bounded rotating batch
of active orders and orders with an exact outstanding fill-notification
quantity. Aggregate receipt quantities as PostgreSQL numeric, preserving
exact comparison, client key binding, and the established notification
activation floor. A noncanonical or unrepresentable old receipt takes the
ordinary exact Python compatibility path. A changed binding, failed check or
uncertain observation cannot authorize a broker read or suppress work.
The child reselects current candidates before transport, and its existing
post-read binding and idempotent insert fence remain in place.

Maintain the 60-second account cadence during market or active/recovery work.
An established local PAPER account in an ordinary waiting or successful
cycle can refresh every 180 seconds outside the exchange and adjacent
preparation periods. Use a short current command/obligation observation to
return promptly to active cadence. Use actual exchange hours, the persisted
cycle deadlines and current command states. Treat missing schedule, unknown
state, connection failure, and a prior collection refusal as active. Keep
the ordinary ten-minute display expiry and independent fresh broker
reconciliation before any financial action. Keep the existing periodic fill
backstop for late or externally committed receipts.

The latest bound-account obligation must match enabled current automation
control, with the kill released and a retained PASS. A terminal BLOCKED cycle
from a prior control generation only allows quiet cadence when its recorded
terminal event confirms the block belonged to older authority. A current or
later blocking event still keeps normal cadence, including a block appended
to an older cycle by a newer owner. Missing or inconsistent block history,
concurrent nonterminal obligations and unresolved commands also keep normal
cadence. The collector makes these observations in the existing read-only
snapshot and sends no financial authorization to the broker child.

## Health observations

Use 30-second steady Docker health probes for the five automation-profile
application roles. Keep five-second startup probes under the same health
commands, timeouts, retry counts and startup grace. The panel already probes
every 30 seconds. PostgreSQL retains its startup and ongoing readiness
checks. Application watchdogs retain independent active deadlines and
current health verdicts. A failed owner or an overdue callback cannot borrow
freshness from a responsive helper. A longer Docker sampling interval can
extend the time to a reported unhealthy container status; readiness and
supervised deadlines keep their own checks.

Increase the SHADOW supervisor's quiet heartbeat period from three to twelve
seconds after a worker completes. Keep the shorter period while an upstream
backup completion is pending, the existing hard operation deadlines, and the
bounded child that owns file status and drain acknowledgement. The SHADOW
health reader's pulse expires at 30 seconds.

## Host headroom

Separate discretionary tooling from the running application and database.
Use an independently budgeted tooling slice for bounded private test
containers and diagnostic readers. Preserve the existing admission reserve,
durable failure evidence and per-container memory/CPU limits. Verify the
slice exists and is the actual parent before counting it as qualified.
BuildKit's daemon and service-started containers require separate accounting.

Use 2 GiB of available Windows RAM as the operating target. Qualify a 6 GiB
WSL ceiling first, with actual open/close and backup, restore and backtest
working sets. A physical backup client previously needed 2 GiB of charged
memory by itself. Select a restart window only after host/guest headroom,
pressure, swap, OOM and all of those deadlines pass the trial plan. If the
complete workload needs more memory, stagger discretionary work or move it to
another Linux host. WSL cache release remains an independently observed
outcome.
