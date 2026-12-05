# Bounded query statistics on the owner PAPER primary

On December 5, 2026, the owner authorized enabling `pg_stat_statements` to
investigate repeated verification and SQL work while financial inputs are
unchanged. This is a physical observability operation on the existing PostgreSQL
16 PAPER primary. It changes neither application images nor financial authority.

Load the already bundled `pg_stat_statements` module through PostgreSQL's supported
`ALTER SYSTEM SET shared_preload_libraries` setting, preserving any existing
preloaded modules. Preserve the existing `compute_query_id=auto`. Use a maximum of
5,000 tracked statements, `track=top`, `track_planning=off`, and `save=on`. These
bounded PostgreSQL defaults collect calls, execution duration, rows, block access,
temporary-file work and WAL volume without recording planning time. Keep
`track_io_timing` unchanged; block timing is unavailable while it is disabled.
Execution duration is elapsed server time, not a CPU measurement.

Install the extension in a dedicated `sentinel_monitoring` schema. Query its
schema-qualified views and give no new application-role privileges. Do not put
the extension's views/functions in `public`, modify Sentinel's guarded schema,
disable the operational DDL witness, or change catalog proof contracts. If the
existing integrity contract refuses this additive extension, stop and report the
refusal instead of changing the contract as part of this operation.

Record original effective settings, config-file values and PostgreSQL/container/
volume identities in bounded shared recovery evidence. Require healthy current
PAPER roles, no in-flight/uncertain orders, an idle acquisition/execution boundary,
no protected backtest or restore work, and verified backup/WAL readiness. Let any
existing integrity worker finish before the database interruption. Use one
graceful restart of the existing PostgreSQL container; do not recreate its image,
container or volume. Preserve the canonical book, journal, source history,
long-only/unlevered guards, UNKNOWN outcomes, archive configuration and the
existing `plan_cache_mode=force_custom_plan` setting. LIVE remains forbidden.

After restart, create the extension, verify effective limits and actual query
statistics, and require the same system/container/image/mount identities plus
healthy application recovery and fresh backup/WAL-chain evidence. Keep expected
restart-review history visible rather than acknowledging it automatically.
Capture counter deltas without resetting shared statistics. Correlate normalized
query counts and elapsed time with verification subjects, attempts and relevant
input identities; query statistics alone cannot decide that repeated work is
unnecessary or attribute every query to an application service.

Rollback drops only this extension and its dedicated empty schema, restores the
recorded preload setting through supported configuration, and gracefully restarts
the same database container. It never deletes financial data or recovery history.
Future installations and restores must retain this selected monitoring setting
or explicitly record its absence; missing query statistics never grants trading
readiness. Compare resource cost under actual PAPER load rather than assuming
that instrumentation has no overhead.

This operation is separate from application release/activation and full restore
qualification. It does not claim a new performance certification or authorize a
merge of its documentation pull request.

Reference: [PostgreSQL 16 pg_stat_statements](https://www.postgresql.org/docs/16/pgstatstatements.html).
