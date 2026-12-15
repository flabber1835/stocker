# Observe one RC1 shadow evening

Use the isolated planning journal with a published preceding close and
the scheduled shadow environment, without a PAPER DSN. Run the observation
manually instead of the timer on the host under qualification. Retain each
JSON result separately, including refusals.

```bash
umask 077
receipt=$(mktemp "$STOCKER_RC1_DIRECTORY/evening.XXXXXXXX") || exit 1
python -B -m stocker_batch.rc1_qualify > "$receipt"
```

The normal New York calendar, SIP delay and dated review still apply.
UTC stamps record when this process finished checking each input, including
any local reuse. They bound local readiness. They cannot establish the
provider's first publication time. Record independent source receipt
times and any missing review separately. Compare with the actual scheduled
wake, host time synchronization and measured deadlines.

Use the existing simulated opening once. Under the offline writer lock,
compute the new projection and equity inside a rollback-only savepoint.
Recompute from the same collected panel and preceding journal state, then
commit only on byte-equivalent canonical results and equal simulated marks.
A discrepancy blocks publication. Previously committed collection and
simulated receipts survive. Reuse after publication is reported separately
and supplies no new replay evidence. A retry may lack stage timestamps.
This checks deterministic planning, without claiming a second acquisition,
independent implementation, pre-open availability or broker execution.
Keep the published plan digest with the capture and host observation.
