# December 9 PAPER opening evidence

The saved WAITING_OPEN event used fence 2189. The scheduler released its
lease overnight and resumed on fence 2647 for the scheduled execution.
The account collector published on each minute in the opening window. None
of those December 9 rows carried an opening observation. The receipt reader
had required the current lease to equal the last cycle transition's fence,
although the scheduler leaves a valid waiting cycle untouched when it resumes.

For a new read-only PAPER receipt on a resumed waiting cycle, require the
current generation, binding, plan, unique obligation, latest original
WAITING_OPEN transition, exact scheduled wake and clean reconciliation. The
new fence must be newer, acquired after the transition, and held by a current
waiting instance with a fresh signed-authority verdict obtained after that
acquisition. Bind the independently checked positions and orders to the new
fence. The usual scope rechecks apply to each read and publication. Revoking
or replacing that fence invalidates its receipt.

Execution begins in a committed transition before the execute callback
registers. The December 9 projection signed a broker stop at 14:31:00.395Z
and recovered nine seconds later with the same prior-day observation. The
journal also retained a prior plan's unfilled, never-sent BUY. During the
active opening a display reader may continue to identify that stub through
the full retirement proof while its original clean observation remains the
latest one. Require a matching current fence, no current-plan command and
the original opening time limit. Its classification grants no transport,
recovery or account-reservation permission.

If the first executing composition has only a dated positive broker
observation and the callback has yet to register, recollect it within the
existing thirty-second window measured from scheduled execution. Both
composition and final publication must check that window. Explicit adverse
evidence, unknown or working commands, loss of an independent capability
and an exhausted window follow the ordinary incident path immediately.
Every financial observation keeps its original date. Historical reviews
retain their original sequence and acknowledgement state.
