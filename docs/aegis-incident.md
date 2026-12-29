# Aegis Max PAPER incident hold

The installed daily close and PAPER workers can revoke permission to submit
orders. They cannot grant it. Keep the operator's existing paper-state/HOLD
independent. Leave market collection, evidence retention, model evaluation
and observation running. No change to the epoch, strategy, exposure,
account, order identities, scheduled windows or LIVE authority.

## When to stop

Record the first failed daily integrity check, failed opening or unresolved
recovery, including partial, uncertain and unverified results. A failed
PAPER preflight also stops dispatch on an integrity failure. Ordinary
acquisition delays, an unavailable broker during a read-only preflight,
routine busy checks, closed sessions, optional input warnings and offline
qualification do not themselves prove a defect. Keep their existing alerts,
retry limits and fresh-source checks. Never treat an incomplete close or a
failed preflight as authority to trade. Missing workers and abrupt process
loss still rely on existing missed-slot alerts, intent claims and the
mandatory verified predecessor. A plausible but incorrect decision that
passes every check requires an operator to set HOLD.

## Durable evidence

Create max-incident.json in the private Testudo base outside replaceable
research and execution state. Exclusive creation is the stop. Flush the
file and directory. A concurrent report, clean retry, fresh close, restart
or package replacement cannot overwrite or clear it. Even an empty file,
directory, dangling link or unreadable marker blocks orders. Preserve the
first UTC timestamp, worker, revision and sanitized diagnostic fields.
Keep deeper evidence in the existing private dated reviews, independent
captures and history, command journal and service logs. Never copy broker
responses, exception text, holdings or credentials into the marker or alert.
Raise a visible failure if persistence fails. If storage fails before
file creation, a persistent stop cannot be guaranteed. Treat a write
failure as urgent, stop execution timers, verify the independent manual
hold and repair storage before any resumption.

Recheck both stops at startup and each dispatch authorization. A stop does
not cancel a submitted order or liquidate assets. Held recovery may only
inspect an existing claim by its original ID with the existing validated
source and read-only protections. It cannot create a quiet approval, retry
a submission or resolve UNKNOWN by assumption. Expose the existing hold
alert to the local monitor and suppress proposed orders including cached
plans. Notification delivery is independent of enforcement.

## Operator procedure

1. Confirm the stop locally. If needed set the separate manual HOLD. Preserve
   the incident, logs, original releases, inputs, account and command history
   before any intervention. Check outstanding orders directly against their
   original identities. Escalate any gaps or ambiguous outcomes.
2. Reproduce the first divergence offline. Test the fix and replay from
   the pinned epoch through the latest accepted close. Retain both histories.
   Reconcile the actual PAPER account, fills, cash and open orders against the
   expected portfolio. Present differences and any corrective orders for
   separate owner review. Never patch historical approvals to force parity.
3. Obtain explicit owner approval to resume. With execution timers paused
   and all workers idle, verify the reviewed incident digest and archive that
   exact file under a fresh private name on the same filesystem. Retain all
   evidence. Leave any separately imposed HOLD in force until its owner
   releases it. Recheck the installed version, model, journal, account,
   monitor and next scheduled preflight. No late replay or automatic repair.

Qualify against the installed paired release with the invested account
unchanged. Require the usual locked replay, read-only broker comparison,
service and rollback checks, and no active incident before a normal switch.
Verify the paired packages and observers again after installation.
