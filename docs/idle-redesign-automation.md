# Park verified waiting automation

The PAPER worker can reach the same undecided pre-open wait hundreds of times
between preparation and execution. The deployed three-second control and
heartbeat interval remains the bound for observing changes and demonstrating
main-loop progress. Use the heartbeat as a wake to check for work. The full
automation tick runs when work becomes due, a dependency changes, or the
temporary scheduling observation expires.

Enter this path only after the normal tick returned WAITING for the same
current generation's WAITING_OPEN cycle, or its successful, missed-state-only
or superseded terminal result in the same schedule. Take the same native
dependency observation on both sides of the ordinary tick before parking. Bind
the observation to the owner, fence, generation, calendar obligation, host and
database clocks, and the earliest eligible business wake. Include exact native
versions of materialized cycle rows and cycle event rows, qualified public
relation identity, and the PAPER operational revision. The revision is an
additional wake signal. Physical row versions separately cover mutations to
cycle fields projected out of the revision trigger and edits to existing
history. The new scheduler observation stores no event payload or permission.
It declines beyond 64 cycle headers or 2,048 event headers, a bounded
admission separate from the existing proof shortcut. The existing 256-event
ordinary-lineage proof and its special-genesis/recovery exclusions stay intact.

Sample the starting witness after the committed heartbeat. Open a separate
short-lived connection for the post-tick witness so it always samples committed
state. The ordinary tick may leave a read transaction on its own connection
after loading a durable transition or recovered lineage. The scheduler
observation leaves that transaction to its existing owner. A failed or reused
observer connection declines parking.

Pending or unknown commands, any other nonterminal cycle, a changed owner,
generation, calendar obligation, source revision or database context,
unsupported catalog shapes, lost connection, clock regression, and an
expired or due observation return to the ordinary tick. A thirty-second
absolute limit forces a new ordinary observation even when data is unchanged.
Compare every accepted wall, database and monotonic sample to the previous
accepted sample as well as to the initial observation. The initial clocks
stay fixed for expiry. A backwards step between the final wake calculation
and sleep cancels the park and starts another ordinary loop immediately.
Retain the exact owner, fence token, generation and acquisition clock across
both sides of the initiating tick. The next control-hook wake is still part
of the scheduler's earliest-deadline calculation.
The ordinary path handles every retry, adoption, transport, recovery,
disabled or killed state, and fresh guarded callback. The parked path uses
the same main-loop lease and instance pulse and retains the bounded control
hook on each ordinary control poll. That hook owns expiry, revocation,
prewarm and idle authority observations independently. A parked iteration
skips the redundant final pulse unless the hook has approached the next
heartbeat deadline, while retaining renewal after genuinely slow work.

Use the existing production worker entry point. Keep the change local until
the backed delivery and before/after diagnostic are verified. Test the actual
scheduled path with unchanged inputs and changes to the cycle, its history,
in-flight/UNKNOWN state, authority and wake boundary. Test loss of the
observation or clock coherency and assert the real ordinary route runs again.
