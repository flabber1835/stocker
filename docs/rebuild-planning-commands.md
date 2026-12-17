# RC1 planning commands

The [trading-day contract](rebuild-trading-day.md) defines six planning
commands exposed through `python -B -m stocker_batch`. Register each with
its own handler at its existing position in the parser. The top-level
entry point still validates arguments and selects the database before
dispatch. Pass the selected planning connection string to the handler.
Keep imports of the individual jobs local to their handlers.

| Command | Successful statuses |
| --- | --- |
| `rc1-history-coverage` | inspected |
| `refresh-rc1-universe` | classified |
| `rc1-shadow-evening` | projected, skipped |
| `rehearse-rc1` | projected |
| `project-rc1-close` | projected |
| `collect-rc1-close` | collected, reused |

Keep existing argument names, types, order, defaults and help. Require
`STOCKER_PLANNING_DSN` even when a PAPER connection is configured. Pass the
original environment to the evening job for its independent isolation
checks. Emit the same sorted JSON on standard output and return zero for
the statuses above, one for other job results. Parser errors still exit
with code two. Preserve the independent PAPER commands, scheduled hosts
and manual review behavior.
