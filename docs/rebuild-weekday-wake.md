# Stage a disabled weekday wake task for the simulation window

# Qualifying weekday wake on the Dell

The existing startup task keeps the simulation guest open. An additional
disabled Windows task requests a weekday wake at 16:10 UTC and holds off
automatic idle sleep until 08:30 UTC the next day. Anchor the weekday to
the original UTC start even after midnight. Friday evening continues into
Saturday UTC. The Windows display zone does not shift either boundary.

Keep the 23:40 New York repair attempt. It starts at 04:40 UTC during
standard time and 03:40 UTC during daylight saving time. Reserve 25 minutes
for collection, 90 for replay and 90 for backup. In winter these three
service timeouts run through 08:05 UTC, leaving 25 minutes for timer
accuracy, database startup and transitions. Summer adds an hour of margin.
This covers one on-time pass. Delayed launches, overlapping work and
restarts may exceed the window. Check the failure alert and the verified
backup separately even when the close is current.

The hold lasts at most 16 hours 20 minutes on AC power, including healthy
weekdays. Set the task execution limit to 17 hours and stop on a clock
jump back before the start. A delayed launch uses only the time still
left. Weekend starts and launches outside the window skip the hold.
Holidays share the weekday power window. Linux owns the exchange calendar
and checks for missed sessions.

Build the optional definition with `New-RC1WakeTask.ps1` alongside
`Hold-RC1Window.ps1` in the private, stable Windows deployment directory.
Inspect the disabled definition in memory. The task uses the same owner,
limited privilege and password-free logon as the startup task. The hold
requests only system availability on AC power. It does not request a
lit display, adjust a power plan, run WSL, read settings or start jobs.
Task termination also ends the request. Neither script registers a task.

Registration, activation and physical testing require a separate operator
decision. Before relying on unattended runs, verify enabled AC wake timers,
hardware support, owner logon and an actual sleep and wake cycle on the
plugged-in host. Observe the earlier inventory, close, rolling page,
17:05 check, late recovery attempts and release of the hold. Qualify a missed close separately
by checking the persistent failure marker on the next startup. A power
outage, forced sleep, disabled timer or unavailable guest can still
prevent a run. A successful task definition test cannot prove wake-up.
