# Stage a disabled weekday wake task for the simulation window

# Qualifying weekday wake on the Dell

The existing startup task keeps the simulation guest open. An additional
disabled Windows task requests a weekday wake at 16:10 UTC and holds off
automatic idle sleep until 05:15 UTC the next day. This covers 12:15 through 23:40
New York time on both sides of daylight saving. The start is fixed in
UTC so changing the Windows display zone does not shift it. Anchor the
weekday to the original start even after UTC midnight. Friday evening
continues into Saturday UTC. Bound the task to 14 hours and stop on a
clock jump back before the start. This is an unregistered definition. Extending the
AC window keeps the system available longer on healthy days as well. A delayed
launch uses only the time still left. Weekends and late launches skip
the hold. Holidays share the weekday power window. Linux owns the
exchange calendar and checks for missed sessions.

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
