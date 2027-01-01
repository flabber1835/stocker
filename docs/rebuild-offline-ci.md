# Required offline checks and coverage

The [held Roth release](aegis-roth-integration.md) adds required evidence,
wire protocol, transition, execution, journal restore, guest separation and
integration cases. Both Linux jobs exercise simulated responses and private
databases. The Windows checks exercise the timer and rollback with fixtures.
Node checks the isolated command, redaction, holds and generation changes.
CI never receives account credentials or sends orders.

Keep the required `offline-planning` and `offline-coverage` jobs independent.
Each uses a dedicated PostgreSQL 16 service with per-test private databases,
and separately exercises local disposable clusters, systemd tooling and the
logger. Both run on the reviewed pull request merge commit. Allow at most
75 and 120 minutes respectively. A failed worker or an incomplete report
fails its job. The normal local pytest command stays unchanged.

Use two concurrent workers in each Linux job. Both discover the same full
inventory. Assign whole test modules to disjoint workers using deterministic
cost hints for expensive modules from PR 1224's runner timings and the number
of cases for other files. The hints affect assignment only. Balance without
changing module order within each worker. Use separate short temporary
directories and single-threaded numerical libraries. Check both discovery
lists, duplicate identifiers and the complete combined list of finished
tests before accepting either report.

The uninstrumented run combines each worker's JUnit results and requires a
pass exactly once for each case named in `offline_ci.REQUIRED` plus every
reported case in the required recovery and IRA modules. Missing modules,
skips, duplicates and errors in those checks block delivery. Recoveries and
interrupted backups remain part of this gate. Require the individual
[restart, module and two-lot scenarios](aegis-roth-restart-qualification.md)
even if other cases from the same module pass.

Measure branches on the separate runner. Combine both sets of branch arcs
and report line and branch totals for the batch, deployment, backup, IRA,
market, projection and preservation Python modules. Require evidence of
execution for the critical recovery, reader and market paths. Coverage
excludes child processes, JavaScript, PowerShell and service definitions.
The Windows job independently exercises those launchers and the Node
transports with offline fixtures. Coverage is reported without a minimum
percentage. CI cannot authorize trading or replace a host qualification.
