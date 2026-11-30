# November 30 PAPER fill reconciliation

The exact VIA order reported 27.751147267 filled shares and an average of
47.960539. Seven independently identified executions had principal
1330.95999997998 and a weighted mean of about 47.960539691369. The six-place
average agrees with truncation to a microdollar. The old comparison admitted
only the nearest half of the displayed unit, so each retry refused the same
terminal order.

For an identified Alpaca PAPER account, an average serialized with six decimal
places can describe either the existing nearest rounding interval or the exact
mean from the displayed value up to, but excluding, the next microdollar.
Use exact rational arithmetic in current, historical, and durable validation.
Other broker identities and precisions retain their existing bounds. The
principal and cash still come from the individual owned executions. Quantity,
identity, posted cash, notional, and coverage checks remain independent.
Retain the exact lookups used by the validator with a refused observation.

One discrepant read allows another automatic recovery attempt. Two separately
timed reads of the same owned, exactly looked up FILLED order, accounting for
every share with the same native execution IDs and economics, establish a
reproducible integrity failure. Use the existing PAPER data-integrity stop and
notification policy for that outcome. An incomplete history, a working order,
a different fill set, or replay of the same observation provides no such proof.
The first refusal is stored by its full content digest. A lookup by the
disputed economics permits a bounded comparison across a restart.

In the activity API, the terminal one-share fill time rounded up from
14:39:22.10349477 to 14:39:22.103495. An earlier partial execution in the
same terminal batch carried transaction time 14:39:22.104769, preceding the
terminal order update at 14:39:22.10487856. Its explicit partial status, positive
remainder, and cumulative shares independently identified its position before
the terminal fill. For a FILLED PAPER notional buy, activity validation may
accept such a partial execution within the terminal UTC second and no later
than the order update. Require the exact same order, positive execution
quantity no greater than cumulative quantity, and cumulative quantity plus
the positive remainder equal to terminal filled shares. Ordinary terminal
activities retain the existing wire timestamp precision bound. Store original
timestamps in evidence. Notification and retail activity history use the same
PAPER interpretation.

## Runtime compatibility

The installed image identifies Git revision
`ba017fc71bcf2e7da48a46790d30579a84cb0f1c`. Its Git archive contains 537
Sentinel Python files with source closure
`3f0c03c819637bd171d1693f01a1fd5cad9b27257dd9b2e250ec981ccad4e64f`.
Use the canonical source-history generator on that predecessor and the
committed application candidate to record the complete schema-122 successor.
Preserve the schema-121 historical inventories and their independent pins.
The transition grants no financial authority. Qualification must recognize
the installed source only for the complete candidate tree and refuse any
changed or missing implementation file, including the new integrity check.

The change to the shared reconciliation module is confined to the account
error path after a validation refusal. Wealth Core input compilation uses
the same bytes as before on every successful path. Retain the predecessor's
economic contribution only for this exact module digest with the same local
dependencies. Qualification reconstructs the previous Git source by undoing
the two error-handler lines and checks its independent digest. Neighboring
edits acquire their own identity. Runtime admission checks the new executable
and the execution-only helpers separately.
