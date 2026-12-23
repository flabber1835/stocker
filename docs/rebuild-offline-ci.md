# Required offline checks and coverage

The [trading-day contract](rebuild-trading-day.md) requires the
`offline-planning` check for changes to `rebuild`. Allow 35 minutes for
setup, the full suite with synthetic provider responses and result checks.
Hosted runners have exhausted 20 minutes with 79–90% of the suite complete.
The limit bounds a stalled job. Successful jobs finish immediately.
Local developers retain the existing pytest command and optional host tools.

The PostgreSQL service supplies disposable databases. The runner also
needs local PostgreSQL 16 tools for provisioning and restoring isolated
clusters, plus `systemd-analyze` and the logger executable for offline
service verification. Check those tools before running pytest. After
pytest, including a failed run, require a passing result for each of the
fifteen named deployment and recovery cases that can skip without local
PostgreSQL. These include a 21-order automatic transition with a delayed
sale and missing or conflicting automatic reviews during backup and
recovery. Reject missing, skipped, duplicate or failed cases. Review
changes to those names alongside any test split or replacement.

Run branch measurement separately so tracing cannot consume the required
job's time budget. Allow 50 minutes for this measurement because the
instrumented suite can exceed 30 minutes on a hosted runner.
Use the same tests and isolated setup on a different
runner with a CI-only coverage dependency. Report executed lines and
branches separately for the combined `stocker_batch` and `deploy` Python
sources. These figures cover code executed in the pytest process. They
exclude child processes, PowerShell and service definitions. Report
coverage without a minimum percentage. A missing report is a failed
measurement. Neither check enables trading or qualifies a physical host.
