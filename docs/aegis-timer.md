# Aegis Max user timer

Render one service and one timer for the existing `stocker-testudo` user
manager. Only the timer has an installation target. Rendering never contacts
systemd, alters the Testudo units or starts a job. Pin the runner under
`research/max-<full lowercase commit SHA>` and use the existing isolated
Python runtime in `release-0a1c5525d`. Installation and activation are
separate host operations.

Run on weekdays at 17:20, 19:20, 21:20 and 23:20 in America/New_York,
following Testudo's 17:05, 19:05, 21:05 and 23:05 schedule. Order the job
after any concurrent database startup, capture, repair and close work without
starting those jobs. A persistent timer can trigger one catch-up when the
manager resumes. The runner must check exchange dates, completed closes,
evidence availability and duplicate sessions on every start. It must refuse
unrecoverable gaps instead of backdating a new market supplement.

Use a oneshot service. Allow one automatic retry after 90 seconds within a
45-minute window. Cap each attempt at ten minutes with 20 seconds to stop.
The next two-hour timer slot can retry a failed session. Keep the normal
service result and journal available for diagnosis. The runner owns the
exclusive state lock, atomic commits and retryable failure records.

Run unprivileged with a private umask and an empty inherited environment for
Python. The runner reads the existing protected market configuration for
its fixed read-only requests. No connection settings or credentials go into
the units. The runner must verify the fixed local PostgreSQL Unix socket and
open only read-only transactions. Filesystem permissions alone cannot enforce
database read-only mode.

Set both the working directory and temporary directory to the pre-created
private `/home/stocker-testudo/testudo/research/max-state` directory. Disable
privilege escalation, core dumps and bytecode writes. Keep the host network
unchanged. The existing WSL user manager has no verified support for
unprivileged mount namespaces. The runner must confine all writes to its own
state directory and open source files read-only. The unit alone does not
isolate same-user files. Verify the rendered units under the target user
manager and confirm the runtime's identity and path guards before activation.
